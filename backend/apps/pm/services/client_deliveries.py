"""把核准月结中的对客字段冻结成月报；登记回执与建立异议单使用同一事务。"""
from django.core.exceptions import ValidationError
from kit import money
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from ..client_delivery_declaration import RECEIPT, REPORT, RESOURCE
from ..models import ClientDelivery, ClientReceipt, ConfirmationStatus, MonthResult, MonthlyMetric, MonthlyTarget, ProjectException
from .exception_sources import active_members, can_read, source_label
from .month_results import get_confirmed_month_result, month_result_source_reviews
from .operations import _project_lock, _required_text
from .project_exceptions import can_create_in_department, fingerprint

BASE_FIELDS = ("id", "project_id", "period_month", "project_name", "revision_no", "selected_income_amount", "income_basis_code")
EXTRAS = {"target_gsv": ("pm.monthly_target", MonthlyTarget, "target"), "final_gsv": ("pm.month_metric", MonthlyMetric, "metric")}
RELATIONS = ("result__project_version", "target__project", "metric__project_version")


def writable(policy, row, action, field):
    try:
        policy.require_write_fields(RESOURCE, action, row, (field,))
        return can_read(policy, RESOURCE, row, (field,))
    except PolicyDenied:
        return False


def plain_result(policy, result):
    return can_read(policy, "pm.month_result", result, BASE_FIELDS)


def can_open_report(policy, row):
    """即使已出过月报，下载及回查也实时重验原结款、月度目标和实绩字段。"""
    if not can_read(policy, RESOURCE, row, (REPORT,)) or not plain_result(policy, row.result):
        return False
    return all(can_read(policy, resource, getattr(row, relation), ("project_id", "period_month", key))
               for key, (resource, _, relation) in EXTRAS.items() if getattr(row, relation + "_id"))


def downloadable(policy, row):
    try:
        return can_open_report(policy, row) and policy.read_fields(RESOURCE, "download", row).get(REPORT) == "PLAIN"
    except PolicyDenied:
        return False


def receipt_member(policy, delivery):
    """业务授权与当前在职的项目成员身份同时满足才可代客户发起异常。"""
    if not can_create_in_department(policy, delivery.result.project_version.department_id):
        return None
    return active_members(delivery.project).filter(employee__account=policy.current_user()).order_by("pk").first()


def publication_basis(policy, result):
    """不同品牌可选不同的对客指标；金额和来源均从服务器重新查取。"""
    if (result.income_basis_code != MonthResult.IncomeBasis.RECOGNIZED or result.selected_income_amount is None
            or not plain_result(policy, result) or month_result_source_reviews([result.pk]).get(result.pk)):
        return None
    report = {"brand": result.project_version.project_name_snapshot, "month": result.period_month.strftime("%Y-%m"),
              "settlement_amount": money.fmt(result.selected_income_amount)}
    sources = {}
    for key, (resource, model, relation) in EXTRAS.items():
        row = model.objects.filter(project_id=result.project_id, period_month=result.period_month,
            status_code=ConfirmationStatus.CONFIRMED).order_by("-revision_no").first()
        if key == "final_gsv" and row and not (row.gsv_confirmation_note or "").strip():
            continue
        if row and getattr(row, key) is not None and can_read(policy, resource, row, ("project_id", "period_month", key)):
            sources[relation] = row
            report[key] = money.fmt(getattr(row, key), 6)
    digest = fingerprint([result.pk, {rel: row.pk for rel, row in sources.items()}, report])
    return report, sources, digest


def scoped_result(policy, project_id, month):
    result = get_confirmed_month_result(project_id=project_id, period_month=month)
    if not result or not plain_result(policy, result):
        raise PolicyDenied("scope")
    return result


def publish(policy, project_id, month, data, key):
    """项目锁与月结确认共用，旧窗口的基础版本或来源一旦变化即要求重新预览。"""
    _project_lock(project_id)
    result = scoped_result(policy, project_id, month)
    owner = Ownership(department_id=result.project_version.department_id)
    if not writable(policy, owner, "publish", REPORT):
        raise PolicyDenied("field")
    digest = fingerprint(data)
    existing = ClientDelivery.objects.filter(request_key=key).first()
    if existing:
        if existing.digest != digest or not can_open_report(policy, existing):
            raise ValidationError("提交标识与当前交付不符。")
        return existing
    versions = ClientDelivery.objects.filter(project_id=project_id, period_month=month)
    latest = versions.order_by("-revision_no").first()
    if latest and not can_open_report(policy, latest):
        raise PolicyDenied("scope")
    revision = latest.revision_no if latest else 0
    basis = publication_basis(policy, result)
    if not basis or data["basis"] != basis[2] or type(data["base_revision"]) is not int or data["base_revision"] != revision:
        raise ValidationError("月结来源或交付版本已变更，请刷新后核对。")
    next_steps = _required_text(data["next_steps"], "下月动作", 1200)
    selected = data["fields"]
    if (not isinstance(selected, list) or any(not isinstance(k, str) or k not in EXTRAS for k in selected)
            or len(selected) != len(set(selected)) or any(k not in basis[0] for k in selected)):
        raise ValidationError("请选择已确认且获准展示的对客字段。")
    report = {k: value for k, value in basis[0].items() if k not in EXTRAS or k in selected}
    report["next_steps"] = next_steps
    # 相同版本内容只交付一次；金额相同但原月结改版时仍可另存有新来源的版本。
    refs = {EXTRAS[k][2]: basis[1][EXTRAS[k][2]] for k in selected}
    if latest and latest.result_id == result.pk and latest.report == report and all(
            getattr(latest, rel + "_id") == (refs[rel].pk if rel in refs else None) for rel in ("target", "metric")):
        raise ValidationError("与已生成的客户月报相同。")
    return ClientDelivery.objects.create(project_id=project_id, period_month=month, result=result,
        revision_no=revision+1, report=report, **refs, actor=policy.current_user(), request_key=key, digest=digest)


def save_receipt(policy, project_id, month, pk, data, key):
    """将异议与可分派的异常单原子落库；回执始终绑定用户选中的历史版本。"""
    _project_lock(project_id)
    delivery = ClientDelivery.objects.select_related(*RELATIONS).filter(pk=pk, project_id=project_id, period_month=month).first()
    if not delivery or not can_open_report(policy, delivery) or not writable(policy, delivery, "receipt", RECEIPT):
        raise PolicyDenied("scope")
    kind = data["kind"]
    if kind not in ClientReceipt.Kind.values:
        raise ValidationError("请选择回执类型。")
    note = _required_text(data["note"], "回执依据", 2000)
    actor = policy.current_user()
    member = receipt_member(policy, delivery) if kind == ClientReceipt.Kind.DISPUTE else None
    if kind == ClientReceipt.Kind.DISPUTE and not member:
        raise PolicyDenied("scope")
    digest = fingerprint(data)
    prior = ClientReceipt.objects.filter(request_key=key).first()
    if prior:
        if prior.digest != digest or prior.delivery_id != delivery.pk:
            raise ValidationError("提交标识与当前回执不符。")
        return prior
    receipt = ClientReceipt.objects.create(delivery=delivery, kind=kind, note=note, actor=actor, request_key=key, digest=digest)
    if kind == ClientReceipt.Kind.DISPUTE:
        issue = ProjectException.objects.create(project_id=project_id, month=month, receipt=receipt,
            department_id=delivery.result.project_version.department_id, title=f"客户月报 V{delivery.revision_no} 异议",
            description=note)
        issue.events.create(revision=1, action="CREATE", actor=actor, actor_member=member,
            evidence=source_label(receipt)["label"], note=note, request_key=key, digest=digest)
    return receipt
