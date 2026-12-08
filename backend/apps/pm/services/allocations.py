"""根据明确给定的去向、权重及尾差依据分摊已确认人员成本。"""

import json
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, localcontext
from hashlib import sha256
from itertools import groupby

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q

from apps.hr.employee_cost_models import EmployeeMonthCost, EmployeeMonthCostLine
from apps.hr.models import Employee
from apps.hr.payroll_input_models import SocialInput
from apps.hr.payroll_models import PayrollRecord
from apps.hr.services.employee_costs import get_employee_month_cost_handoff
from apps.hr.services.payroll_crypto import open_payroll_payload, seal_payroll_payload
from apps.org.models import Department
from apps.pm.allocation_models import LaborAllocation, LaborAllocationBatch, LaborAllocationSource
from apps.pm.models import ConfirmationStatus, LiveParticipant, Project, ProjectMember, ProjectVersion
from apps.pm.services.operations import _get, _mark_confirmed, _required_text
from apps.pm.services.project_lifecycle import _midnight
from apps.pm.services.projects import _number
from kit.money import ZERO, round_money


CONFIRMED = ConfirmationStatus.CONFIRMED
DRAFT = ConfirmationStatus.DRAFT
MAX_SOURCES = 500
MAX_DESTINATIONS = 50
RATIO_SCALE = Decimal("0.00000001")
PRECISION_TOLERANCE = Decimal("0.000000000000000001")
SUGGESTION_VERSION = "PM_LABOR_FACTS_V1"
SUGGESTION_ROLES = ("PM", "CONTROL", "CONTENT", "PROJECT_LEAD", "MANAGER", "GENERAL_MANAGER", "DEPUTY_GENERAL_MANAGER")


def _id(value):
    if type(value) is not int or value <= 0:
        raise ValidationError("请选择有效的业务记录。")
    return value


def _month(value):
    if type(value) is not date or value.day != 1 or value.year == 9999:
        raise ValidationError("分摊月份须为有效的月首日。")
    return value


def _optional_integer(value):
    if value is not None and (type(value) is not int or not 0 <= value < 2**31):
        raise ValidationError("时长及项目数须为非负整数。")
    return value


def _optional_amount(value, name, digits=18, scale=2):
    return None if value is None else _number(value, name, digits, scale)


def _manifest_value(value):
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, list):
        return [_manifest_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _manifest_value(item) for key, item in value.items()}
    return value


def _latest_cost(cost, month, department_id):
    summary = get_employee_month_cost_handoff(cost.pk)
    if summary.period_month != month or summary.currency_code != "CNY":
        raise ValidationError("成本归属月或币种与分摊批次不一致。")
    if department_id is not None and cost.department_id != department_id:
        raise ValidationError("部门分摊须采用该部门已确认的人员成本归属。")
    if EmployeeMonthCost.objects.filter(pk=cost.pk).filter(_employee_cost_needs_review()).exists():
        raise ValidationError("人员成本已有新的确认版本，或采用的工资、社保来源已更正，请刷新分摊来源。")
    # 人员应发仍保留完整工资。项目侧先剔除按财务指定月份逐笔计入的利润提成。
    from apps.finance.services.commission_costs import embedded_in_payroll
    return _number(summary.cost_amount - embedded_in_payroll(cost), "可分摊人员成本", 18, 2)


def _destination(entry, employee_id, month, department_id):
    allowed = {"project_id", "department_id", "member_id", "method_code", "allocated_amount",
               "allocation_ratio", "numerator", "denominator", "basis_note"}
    if not isinstance(entry, dict) or entry.keys() - allowed:
        raise ValidationError("分摊去向含未知字段。")
    project_id, target_department_id, member_id = (entry.get(name) for name in ("project_id", "department_id", "member_id"))
    if (project_id is None) == (target_department_id is None) or (project_id is None and member_id is not None):
        raise ValidationError("每个明确去向须指定一个项目或部门。")
    if target_department_id is not None:
        _get(Department.objects, "department_id", pk=_id(target_department_id))
        if department_id is not None and target_department_id != department_id:
            raise ValidationError("部门分摊的部门去向须属于本批范围。")
        return {"department_id": target_department_id, "destination_code": LaborAllocation.Destination.DEPARTMENT}

    project = _get(Project.objects, "project_id", pk=_id(project_id))
    last_day = month.replace(day=monthrange(month.year, month.month)[1])
    if project.starts_on > last_day or (project.ends_on is not None and project.ends_on < month):
        raise ValidationError("所选项目与分摊月份没有相交期间。")
    if department_id is not None and not ProjectVersion.timeline.filter(
        project=project, department_id=department_id, effective_from_at__lt=_midnight(last_day + timedelta(days=1)),
    ).filter(Q(effective_to_at__isnull=True) | Q(effective_to_at__gt=_midnight(month))).exists():
        raise ValidationError("所选项目当月缺少该部门的有效归属版本。")
    if member_id is not None:
        _get(ProjectMember.objects.filter(Q(valid_to__isnull=True) | Q(valid_to__gt=month)), "member_id",
             pk=_id(member_id), project=project, employee_id=employee_id, status_code=CONFIRMED, valid_from__lte=last_day)
    return {"project_id": project.pk, "member_id": member_id, "destination_code": LaborAllocation.Destination.PROJECT}


def _selected_projects(values, *, required):
    if not isinstance(values, list) or len(values) > MAX_DESTINATIONS or (required and not values):
        raise ValidationError("请选择明确的分母项目范围和分摊去向。")
    ids = sorted(_id(item) for item in values)
    if len(set(ids)) != len(ids):
        raise ValidationError("同一项目不能重复选择。")
    return ids


def _basis_day(value):
    if not isinstance(value, str):
        raise ValidationError("请选择依据日期。")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise ValidationError("请选择有效的依据日期。") from None
    if day.isoformat() != value:
        raise ValidationError("请选择有效的依据日期。")
    return day


def _suggestion_basis(basis, month):
    required = {"method_code", "date_from", "date_to", "project_ids", "destination_project_ids"}
    if not isinstance(basis, dict) or not required <= basis.keys() or basis.keys() - required - {"role_code"}:
        raise ValidationError("分摊建议缺少明确范围或方法。")
    method = basis["method_code"]
    role = basis.get("role_code")
    if (method == "LIVE_TIME" and role is not None) or (method == "PROJECT_COUNT" and role not in SUGGESTION_ROLES):
        raise ValidationError("请选择方法适用的负责角色。")
    if method not in ("LIVE_TIME", "PROJECT_COUNT"):
        raise ValidationError("请选择支持的分摊建议方法。")
    start, end = _basis_day(basis["date_from"]), _basis_day(basis["date_to"])
    if not month <= start <= end <= month.replace(day=monthrange(month.year, month.month)[1]):
        raise ValidationError("依据起止日须按顺序落在成本月内。")
    projects = _selected_projects(basis["project_ids"], required=True)
    destinations = _selected_projects(basis["destination_project_ids"], required=False)
    if not set(destinations) <= set(projects):
        raise ValidationError("分摊去向须属于已选分母项目范围。")
    return {**basis, "project_ids": projects, "destination_project_ids": destinations}, start, end


def _bounded_facts(query):
    rows = list(query[:5_001])
    if len(rows) > 5_000:
        raise ValidationError("所选依据事实过多，请缩短日期或减少项目。")
    return rows


def _member_facts(cost, basis, start, end):
    rows = _bounded_facts(ProjectMember.objects.filter(
        employee_id=cost.employee_id, status_code=CONFIRMED, role_code=basis["role_code"],
        project_id__in=basis["project_ids"], valid_from__lte=end,
    ).filter(Q(valid_to__isnull=True) | Q(valid_to__gt=start)).order_by("project_id", "pk"))
    weights = {row.project_id: Decimal(1) for row in rows}
    facts = [[row.pk, row.project_id, row.project_room_id, row.role_code,
              row.valid_from.isoformat(), row.valid_to.isoformat() if row.valid_to else None] for row in rows]
    return weights, facts, None


def _live_facts(cost, basis, start, end):
    from apps.pm.services.live_fact_versions import with_current_live_participants

    rows = _bounded_facts(with_current_live_participants(LiveParticipant.objects.filter(
        employee_id=cost.employee_id, status_code=CONFIRMED, role_code="HOST", left_at__isnull=False,
        session__status_code=CONFIRMED, session__business_date__range=(start, end),
        session__project_room__project_id__in=basis["project_ids"],
    )).select_related("session__project_room").order_by("session__project_room__project_id", "joined_at", "pk"))
    windows = []
    weights = {}
    for project_id, group in groupby(rows, key=lambda row: row.session.project_room.project_id):
        merged = []
        for row in group:
            if merged and row.joined_at <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], row.left_at))
            else:
                merged.append((row.joined_at, row.left_at))
        weights[project_id] = sum(
            (Decimal((right - left) // timedelta(microseconds=1)).scaleb(-6) for left, right in merged), ZERO,
        )
        windows.extend((left, right, project_id) for left, right in merged)
    # 同品牌内已合并，剩余重叠必然涉及不同品牌，待操作者核对实际归属。
    windows.sort()
    conflict = next((
        {"project_ids": [project_id, next_project_id], "starts_at": next_left.isoformat(),
         "ends_at": min(right, next_right).isoformat()}
        for (_, right, project_id), (next_left, next_right, next_project_id) in zip(windows, windows[1:])
        if right > next_left
    ), None)
    facts = [[row.pk, row.session_id, row.member_id, row.session.project_room.project_id, row.session.business_date.isoformat(),
              row.joined_at.isoformat(), row.left_at.isoformat()] for row in rows]
    return weights, facts, conflict


def _suggestion(cost, month, department_id, basis):
    normalized, start, end = _suggestion_basis(basis, month)
    for project_id in normalized["project_ids"]:
        _destination({"project_id": project_id}, cost.employee_id, month, department_id)
    method = normalized["method_code"]
    fetch = _live_facts if method == "LIVE_TIME" else _member_facts
    weights, facts, conflict = fetch(cost, normalized, start, end)
    missing = [project_id for project_id in normalized["project_ids"] if not weights.get(project_id)]
    denominator = sum(weights.values(), ZERO)
    evidence = {"version": SUGGESTION_VERSION, "cost_id": cost.pk, "cost_revision": cost.revision_no,
                "month": month.isoformat(), "department_id": department_id, "basis": normalized, "facts": facts}
    digest = sha256(json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    status = "OVERLAP" if conflict else "MISSING" if missing or denominator <= ZERO else "READY"
    rows = [{"project_id": project_id, "method_code": method, "numerator": format(weights[project_id], "f"),
             "denominator": format(denominator, "f")} for project_id in normalized["destination_project_ids"]] if status == "READY" else []
    return {
        "basis": normalized, "digest": digest, "version": SUGGESTION_VERSION, "status": status,
        "missing_project_ids": missing, "overlap": conflict, "fact_count": len(facts), "destinations": rows,
        "weights": [{"project_id": key, "weight": format(value, "f")} for key, value in weights.items()],
        "total_weight": format(denominator, "f"),
    }, evidence


def suggest_labor_allocation(*, employee_month_cost_id, period_month, department_id=None, basis):
    """用选择的确认事实生成建议，保留完整分母，不暴露个人金额。"""

    month = _month(period_month)
    cost = _get(EmployeeMonthCost.objects, "employee_month_cost_id", pk=_id(employee_month_cost_id))
    _latest_cost(cost, month, department_id)
    return _suggestion(cost, month, department_id, basis)[0]


def _check_suggestion(cost, month, department_id, adopted):
    if not isinstance(adopted, dict) or adopted.keys() != {"basis", "digest"}:
        raise ValidationError("请先预览并采用服务器生成的分摊建议。")
    result, evidence = _suggestion(cost, month, department_id, adopted["basis"])
    if adopted["digest"] != result["digest"]:
        raise ValidationError("分摊建议所用事实已有变化，请重新生成建议。")
    return result, evidence


def _line(entry, source_amount, number, employee_id, month, department_id):
    destination = _destination(entry, employee_id, month, department_id)
    method = entry.get("method_code", LaborAllocation.Method.MANUAL)
    if method not in LaborAllocation.Method.values or method == LaborAllocation.Method.UNRESOLVED:
        raise ValidationError("明确去向须使用已知的分摊方法。")
    amount = _optional_amount(entry.get("allocated_amount"), "allocated_amount")
    ratio = _optional_amount(entry.get("allocation_ratio"), "allocation_ratio", 12, 8)
    numerator = _optional_amount(entry.get("numerator"), "numerator", 22, 6)
    denominator = _optional_amount(entry.get("denominator"), "denominator", 22, 6)
    if (numerator is None) != (denominator is None) or (denominator is not None and (denominator <= ZERO or numerator > denominator)):
        raise ValidationError("明确权重须成对提供，分母大于零，分子不超过分母。")
    if method == LaborAllocation.Method.FULL and numerator is None and ratio is None:
        ratio = Decimal(1)
    if numerator is not None:
        exact_ratio = numerator / denominator
        stored_ratio = exact_ratio.quantize(RATIO_SCALE)
        if ratio is not None and ratio != stored_ratio:
            raise ValidationError("显式比例与所选权重不一致。")
        ratio = exact_ratio
    if ratio is not None and ratio > 1 or method == LaborAllocation.Method.FULL and ratio != 1:
        raise ValidationError("分摊比例须在 0 与 1 之间，全额方法须为 1。")
    if amount is None and ratio is None:
        raise ValidationError("请填写明确金额、比例或权重。")
    raw = amount if ratio is None else source_amount * ratio
    rounded = round_money(raw)
    if amount is not None and rounded != amount:
        raise ValidationError("填写的金额与所选比例落分结果不一致。")
    note = entry.get("basis_note")
    return {
        "line_no": number, **destination, "method_code": method, "numerator": numerator, "denominator": denominator,
        "allocation_ratio": ratio.quantize(RATIO_SCALE) if ratio is not None else None,
        "basis_snapshot": {"basis_note": _required_text(note, "basis_note", 4000) if note is not None else None},
    }, {"allocated_amount": rounded, "unrounded_amount": raw, "rounding_adjustment": ZERO}, ratio


def _source(source, month, department_id):
    fields = {"employee_month_cost_id", "personnel_group_code", "basis_note", "destinations", "rounding_remainder_line",
              "total_live_seconds", "eligible_project_count", "suggestion", "rounding_cent_lines"}
    if not isinstance(source, dict) or source.keys() - fields:
        raise ValidationError("成本来源含未知字段。")
    group = source.get("personnel_group_code")
    if group not in LaborAllocationSource.Group.values:
        raise ValidationError("请选择明确或待确认的人员类别。")
    note = _required_text(source.get("basis_note"), "basis_note", 4000)
    cost = _get(EmployeeMonthCost.objects, "employee_month_cost_id", pk=_id(source.get("employee_month_cost_id")))
    amount = _latest_cost(cost, month, department_id)
    destinations = source.get("destinations")
    if not isinstance(destinations, list) or len(destinations) > MAX_DESTINATIONS:
        raise ValidationError(f"一项成本最多登记 {MAX_DESTINATIONS} 个明确去向。")
    total_live_seconds = source.get("total_live_seconds")
    eligible_project_count = source.get("eligible_project_count")
    evidence = None
    if "suggestion" in source:
        if destinations or total_live_seconds is not None or eligible_project_count is not None:
            raise ValidationError("同一来源须使用已采用建议或手工去向。")
        suggestion, evidence = _check_suggestion(cost, month, department_id, source["suggestion"])
        destinations = suggestion["destinations"]
        if suggestion["basis"]["method_code"] == "LIVE_TIME":
            total_live_seconds = int(Decimal(suggestion["total_weight"]))
        else:
            eligible_project_count = len(suggestion["weights"])
    tail_line = source.get("rounding_remainder_line")
    if tail_line is not None and (type(tail_line) is not int or not 1 <= tail_line <= len(destinations)):
        raise ValidationError("尾差归属须明确指定本来源的一个有效去向。")
    lines = []
    keys = set()
    ratios = []
    with localcontext() as context:
        context.prec = 48
        for number, entry in enumerate(destinations, start=1):
            fields, amounts, ratio = _line(entry, amount, number, cost.employee_id, month, department_id)
            identity = (fields.get("project_id"), fields.get("department_id"))
            if identity in keys:
                raise ValidationError("同一人员成本不能重复分给相同去向。")
            keys.add(identity)
            if ratio is not None:
                ratios.append(ratio)
            lines.append((fields, amounts))
        if sum(ratios, ZERO) - 1 > PRECISION_TOLERANCE:
            raise ValidationError("同一人员成本的比例合计不能超过 100%。")
        allocated = sum((values["allocated_amount"] for _, values in lines), ZERO)
        remaining = amount - sum((values["unrounded_amount"] for _, values in lines), ZERO)
        if remaining < -PRECISION_TOLERANCE:
            raise ValidationError("明确分摊金额不能超过来源成本。")
        unallocated = round_money(max(remaining, ZERO))
        tail = amount - allocated - unallocated
        if "rounding_cent_lines" in source:
            # 等额分摊时每个所选项目只承担一分钱，避免微小成本产生负的项目金额。
            selected = source["rounding_cent_lines"]
            if (tail_line is not None or not isinstance(selected,list) or len(selected) != abs(tail)*100
                    or any(type(i) is not int or not 1 <= i <= len(lines) for i in selected)
                    or len(set(selected)) != len(selected)):
                raise ValidationError("须逐分指定完整的尾差去向。")
            cent = Decimal("0.01").copy_sign(tail)
            for number in selected:
                amounts = lines[number-1][1]
                if amounts["allocated_amount"] + cent < ZERO:
                    raise ValidationError("项目金额不足以承担负尾差。")
                amounts["allocated_amount"] += cent
                amounts["rounding_adjustment"] = cent
            allocated += tail
            tail = ZERO
        if tail_line is not None and tail:
            approved = lines[tail_line - 1][1]
            if approved["allocated_amount"] + tail < ZERO:
                raise ValidationError("指定去向无法承担本次落分尾差。")
            approved["allocated_amount"] += tail
            approved["rounding_adjustment"] = tail
            allocated += tail
            tail = ZERO
        if unallocated or not lines:
            lines.append(({"line_no": len(lines) + 1, "destination_code": LaborAllocation.Destination.UNALLOCATED,
                           "method_code": LaborAllocation.Method.UNRESOLVED, "basis_snapshot": {"basis_note": note}},
                          {"allocated_amount": unallocated, "unrounded_amount": max(remaining, ZERO), "rounding_adjustment": ZERO}))
    source_fields = {"employee_month_cost": cost, "personnel_group_code": group,
                     "total_live_seconds": _optional_integer(total_live_seconds),
                     "eligible_project_count": _optional_integer(eligible_project_count),
                     "classification_snapshot": {"basis_note": note, "rounding_remainder_line": tail_line}}
    return source_fields, {"source_amount": amount, "allocated_amount": allocated,
                           "unallocated_amount": unallocated, "rounding_difference": tail}, lines, evidence


def _seal_amounts(amounts, purpose, identity):
    return seal_payroll_payload({key: format(value, "f") for key, value in amounts.items()}, purpose=purpose, identity=identity)


def _participant_version_digest(participant_ids):
    return sha256(json.dumps(sorted(participant_ids), separators=(",",":")).encode()).hexdigest()


def whole_month_live_basis_changed(batch):
    """正式全月实播分摊会因新增、替换或失效的参与段变更，含后来才出现的其他项目。"""
    digest = batch.coverage_snapshot.get("whole_month_participant_digest")
    if digest is None:
        return False
    from .live_fact_versions import with_current_live_participants
    people = batch.sources.values("employee_month_cost__employee_id")
    month = batch.period_month
    last = month.replace(day=monthrange(month.year,month.month)[1])
    facts = with_current_live_participants(LiveParticipant.objects.filter(
        employee_id__in=people, role_code="HOST", left_at__isnull=False, session__business_date__range=(month,last)))
    return digest != _participant_version_digest(facts.values_list("pk",flat=True))


def _batch_identity(batch_code, revision_no):
    return [batch_code, revision_no]


@transaction.atomic
def record_labor_allocation_batch(*, batch_code, period_month, rule_version, coverage_code, sources,
                                  department_id=None, supersedes_id=None, change_reason=None, actor_id=None,
                                  multi_role_record=None):
    """按批登记明确分摊及未分配余额，个人金额密文保存。"""

    code = _required_text(batch_code, "batch_code", 64)
    month = _month(period_month)
    rule = _required_text(rule_version, "rule_version", 64)
    if coverage_code not in LaborAllocationBatch.Coverage.values or (department_id is None) != (coverage_code == "COMPANY"):
        raise ValidationError("公司批次和部门批次须使用相应的归属字段。")
    if department_id is not None:
        _get(Department.objects, "department_id", pk=_id(department_id))
    if not isinstance(sources, list) or not 1 <= len(sources) <= MAX_SOURCES:
        raise ValidationError(f"分摊批次须包含 1 至 {MAX_SOURCES} 份成本来源。")
    reason = _required_text(change_reason, "change_reason", 4000) if change_reason is not None else None
    chain = LaborAllocationBatch.objects.filter(batch_code=code)
    chain.select_for_update().filter(revision_no=1).first()
    manifest = {"month": month.isoformat(), "coverage_code": coverage_code, "department_id": department_id,
                "rule_version": rule, "sources": _manifest_value(sources), "change_reason": reason}
    if multi_role_record is not None:
        # 岗位个人金额仅放在该版加密凭据中，纳入同一事务与重送比对。
        manifest["multi_role_record"] = multi_role_record
    replay = chain.filter(supersedes_id=supersedes_id).first()
    if replay:
        stored = open_payroll_payload(replay.request_ciphertext, replay.key_version, purpose="pm-labor-batch",
                                      identity=_batch_identity(replay.batch_code, replay.revision_no))
        stored.pop("suggestion_evidence", None)
        if stored != manifest:
            raise ValidationError("同一批次版本内容不同，请登记明确的更正版本。")
        return replay
    latest = chain.order_by("-revision_no").first()
    if latest is not None and (supersedes_id != latest.pk or not reason or latest.period_month != month or
                               latest.department_id != department_id or latest.coverage_code != coverage_code):
        raise ValidationError("更正须引用最新批次、原范围与月份，并填写原因。")
    if latest is None and supersedes_id is not None:
        raise ValidationError("原批次不存在。")
    items = [_source(source, month, department_id) for source in sources]
    employees = [fields["employee_month_cost"].employee_id for fields, _, _, _ in items]
    if len(employees) != len(set(employees)):
        raise ValidationError("同一员工在批次内只允许使用一版成本。")
    project_ids = sorted({fields["project_id"] for _, _, lines, _ in items for fields, _ in lines if fields.get("project_id")})
    evidence = [item for _, _, _, item in items if item is not None]
    coverage_snapshot = {"project_ids": project_ids, "source_count": len(employees)}
    if evidence:
        manifest["suggestion_evidence"] = evidence
        coverage_snapshot["suggestion_project_ids"] = sorted({key for item in evidence for key in item["basis"]["project_ids"]})
    if rule == "WB-LIVE-TIME-V1" and len(evidence) == 1 and evidence[0]["basis"]["method_code"] == "LIVE_TIME":
        coverage_snapshot["whole_month_participant_digest"] = _participant_version_digest(row[0] for row in evidence[0]["facts"])
    totals = {key: sum((amounts[key] for _, amounts, _, _ in items), ZERO) for key in (
        "source_amount", "allocated_amount", "unallocated_amount", "rounding_difference",
    )}
    revision = latest.revision_no + 1 if latest else 1
    ciphertext, key_version = seal_payroll_payload(manifest, purpose="pm-labor-batch", identity=_batch_identity(code, revision))
    try:
        with transaction.atomic():
            batch = LaborAllocationBatch.objects.create(
                batch_code=code, period_month=month, revision_no=revision, supersedes=latest,
                coverage_code=coverage_code, department_id=department_id, rule_version=rule, change_reason=reason,
                coverage_snapshot=coverage_snapshot,
                source_cost_total=totals["source_amount"], allocated_total=totals["allocated_amount"],
                unallocated_total=totals["unallocated_amount"], rounding_difference=totals["rounding_difference"],
                request_ciphertext=ciphertext, key_version=key_version, input_manifest_digest=sha256(ciphertext).hexdigest(),
                created_by_id=actor_id, updated_by_id=actor_id,
            )
    except IntegrityError as exc:
        if chain.filter(revision_no=revision).exists():
            raise ValidationError("该分摊版本已登记，请刷新批次。") from exc
        raise
    for fields, amounts, lines, _ in items:
        protected, source_key = _seal_amounts(amounts, "pm-labor-source", [batch.pk, fields["employee_month_cost"].pk])
        source = batch.sources.create(**fields, amount_ciphertext=protected, key_version=source_key, created_by_id=actor_id, updated_by_id=actor_id)
        rows = []
        for line, line_amounts in lines:
            protected, line_key = _seal_amounts(line_amounts, "pm-labor-line", [source.pk, line["line_no"]])
            rows.append(LaborAllocation(source=source, **line, amount_ciphertext=protected, key_version=line_key,
                                        created_by_id=actor_id, updated_by_id=actor_id))
        LaborAllocation.objects.bulk_create(rows)
    return batch


def _current_confirmed(chain):
    return chain.filter(status_code=CONFIRMED).order_by("-revision_no").first()


def _confirm_source(source, batch, adopted):
    costs = source.read_amounts()
    if costs["source_amount"] != _latest_cost(source.employee_month_cost, batch.period_month, batch.department_id):
        raise ValidationError("分摊保存的来源金额与当前人员成本不一致。")
    if adopted is not None:
        _check_suggestion(source.employee_month_cost, batch.period_month, batch.department_id, adopted)
    assigned = unassigned = ZERO
    for row in source.allocations.all():
        if row.destination_code == LaborAllocation.Destination.UNALLOCATED:
            unassigned += row.allocated_amount
        else:
            _destination({"project_id": row.project_id, "department_id": row.department_id, "member_id": row.member_id},
                         source.employee_month_cost.employee_id, batch.period_month, batch.department_id)
            assigned += row.allocated_amount
    if assigned != costs["allocated_amount"] or unassigned != costs["unallocated_amount"] or (
        assigned + unassigned + costs["rounding_difference"] != costs["source_amount"]
    ):
        raise ValidationError("分摊来源、已分配、未分配及尾差金额不守恒。")
    return costs


@transaction.atomic
def confirm_labor_allocation_batch(batch_id, *, actor_id=None):
    """在项目、员工及稳定批次锁内确认，避免同一成本被多个批次重复消费。"""

    reference = _get(LaborAllocationBatch.objects, "batch_id", pk=_id(batch_id))
    chain = LaborAllocationBatch.objects.filter(batch_code=reference.batch_code)
    older = _current_confirmed(chain)
    batch_ids = {reference.pk, older.pk} if older else {reference.pk}
    projects = LaborAllocation.objects.filter(source__batch_id__in=batch_ids, project__isnull=False).values_list("project_id", flat=True)
    # 分母池里未写入去向的项目也可能有迟到事实，沿原锁序一并冻结。
    basis_projects = set(reference.coverage_snapshot.get("suggestion_project_ids", []))
    list(Project.objects.select_for_update().filter(pk__in=set(projects) | basis_projects).order_by("pk"))
    employees = LaborAllocationSource.objects.filter(batch_id__in=batch_ids).values_list("employee_month_cost__employee_id", flat=True)
    employee_ids = set(employees)
    list(Employee.objects.select_for_update().filter(pk__in=employee_ids).order_by("pk"))
    _get(chain.select_for_update(), "batch_id", revision_no=1)
    batch = _get(chain.select_for_update(), "batch_id", pk=batch_id)
    if batch.status_code == CONFIRMED:
        return batch
    if batch.status_code != DRAFT or chain.filter(revision_no__gt=batch.revision_no).exists():
        raise ValidationError("仅能确认当前分摊草稿。")

    newer = LaborAllocationBatch.objects.filter(batch_code=OuterRef("batch__batch_code"), status_code=CONFIRMED,
                                               revision_no__gt=OuterRef("batch__revision_no"))
    if LaborAllocationSource.objects.filter(batch__period_month=batch.period_month, batch__status_code=CONFIRMED,
                                             employee_month_cost__employee_id__in=employee_ids).exclude(
        batch__batch_code=batch.batch_code,
    ).filter(~Exists(newer)).exists():
        raise ValidationError("同一员工本成本月已被其他当前确认批次采用。")
    manifest = open_payroll_payload(batch.request_ciphertext, batch.key_version, purpose="pm-labor-batch",
                                    identity=_batch_identity(batch.batch_code, batch.revision_no))
    adopted = {item["employee_month_cost_id"]: item["suggestion"] for item in manifest["sources"] if "suggestion" in item}
    totals = {key: ZERO for key in ("source_amount", "allocated_amount", "unallocated_amount", "rounding_difference")}
    for source in batch.sources.select_related("employee_month_cost").prefetch_related("allocations"):
        amounts = _confirm_source(source, batch, adopted.get(source.employee_month_cost_id))
        for key in totals:
            totals[key] += amounts[key]
    if (batch.source_cost_total, batch.allocated_total, batch.unallocated_total, batch.rounding_difference) != tuple(totals.values()):
        raise ValidationError("批次合计与实际来源明细不一致。")
    return _mark_confirmed(batch, actor_id)


def labor_batch_needs_review(relation=""):
    """核对采用的完整批次版本，确认草稿不会替代。"""
    newer = LaborAllocationBatch.objects.filter(
        batch_code=OuterRef(f"{relation}batch_code"), period_month=OuterRef(f"{relation}period_month"),
        status_code=CONFIRMED, revision_no__gt=OuterRef(f"{relation}revision_no"),
    )
    return ~Q(**{f"{relation}status_code": CONFIRMED}) | Exists(newer)


def _employee_cost_needs_review(relation=""):
    """同时核对员工成本版本及其冻结的工资、社保来源。"""
    from apps.hr.services.payroll_versions import effective_payroll_records

    newer = EmployeeMonthCost.objects.filter(
        employee_id=OuterRef(f"{relation}employee_id"), period_month=OuterRef(f"{relation}period_month"),
        status_code=CONFIRMED, revision_no__gt=OuterRef(f"{relation}revision_no"),
    )
    gross = effective_payroll_records("gross", PayrollRecord.objects.filter(pk=OuterRef("payroll_record_id")))
    newer_social = SocialInput.objects.filter(
        employee_id=OuterRef("social_input__employee_id"), period_month=OuterRef("social_input__period_month"),
        revision_no__gt=OuterRef("social_input__revision_no"), status_code=CONFIRMED,
    )
    invalid_lines = EmployeeMonthCostLine.objects.filter(employee_month_cost_id=OuterRef(f"{relation}pk")).filter(
        (Q(payroll_record_id__isnull=False) & ~Exists(gross))
        | (Q(social_input_id__isnull=False) & (~Q(social_input__status_code=CONFIRMED) | Exists(newer_social))),
    )
    return ~Q(**{f"{relation}status_code": CONFIRMED}) | Exists(newer) | Exists(invalid_lines)


def labor_cost_needs_review(relation=""):
    """核对分摊采用的人员成本及工资、社保血缘。"""
    return _employee_cost_needs_review(f"{relation}employee_month_cost__")


def _project_allocation_lines(project_id):
    return LaborAllocation.objects.filter(project_id=_id(project_id), destination_code=LaborAllocation.Destination.PROJECT)


def current_project_labor_batches(queryset, project_id):
    """仅列出仍可供所选品牌采用的批次及其有效人员成本份额。"""
    shares = _project_allocation_lines(project_id).filter(source__batch_id=OuterRef("pk"))
    return queryset.filter(Exists(shares)).exclude(
        labor_batch_needs_review() | Exists(shares.filter(labor_cost_needs_review("source__"))),
    )


def get_confirmed_project_allocations(*, batch_id, project_id, period_month):
    """月结采用当前批次分给本品牌的份额及各自确认成本。"""
    batch = _get(LaborAllocationBatch.objects, "batch_id", pk=_id(batch_id), period_month=_month(period_month), status_code=CONFIRMED)
    if LaborAllocationBatch.objects.filter(pk=batch.pk).filter(labor_batch_needs_review()).exists():
        raise ValidationError("已采用的人工分摊已有更新确认版本。")
    if batch.coverage_snapshot.get("host_manual") or batch.coverage_snapshot.get("multi_role_basis"):
        from .count_shares import labor_basis_changed
        if labor_basis_changed(batch):
            raise ValidationError("人工分摊所用岗位、任期或实播已有变化，请先复核分摊。")
    shares = _project_allocation_lines(project_id).filter(source__batch=batch)
    # 同批其他品牌的成本来源与本项目采用额无关，确认整批时仍核对所有来源。
    if shares.filter(labor_cost_needs_review("source__")).exists():
        raise ValidationError("该分摊所用人员成本已有更新确认版本，或采用的工资、社保来源已更正。")
    return tuple(shares.order_by("source_id", "line_no"))
