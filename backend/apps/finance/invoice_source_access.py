"""开票引用结算时，在具体项目部门交叉校验两份原单的动作及字段。"""
from apps.pm.finance_input_models import SettlementFeedback
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from .services import invoices

INVOICE = "finance.invoice"
INCOME = "finance.income"
LINK_FIELDS = ("settlement_feedback_id", "suggested_gross_amount", "settlement_no")
SOURCE_FIELDS = ("status_code", "project_id", "business_period_month", "settlement_amount", "settlement_no")


def require_source_fields(policy, owner, source_owner=None):
    """凡涉及选择来源和验证差额，须能明文核对原单号、项目月份、状态和结款。"""
    target = policy.read_fields(INVOICE, "view", owner)
    source = policy.read_fields(INCOME, "view", source_owner or owner)
    if any(target[key] != "PLAIN" for key in LINK_FIELDS) or any(source[key] != "PLAIN" for key in SOURCE_FIELDS):
        raise PolicyDenied("field")
    return target, source


def require_start(policy, project, source=None):
    """结算行入口和发票来源候选须指向该部门实际可办理的创建表单。"""
    owner = policy.require_create(INVOICE, {"department_id": project.department_id})
    policy.require_write_fields(INVOICE, "create", owner, invoices.REQUIRED | {"settlement_feedback_id"})
    return require_source_fields(policy, owner, source)


def can_start(policy, source):
    try:
        require_start(policy, source.project, source)
    except PolicyDenied:
        return False
    return True


def require_selected_source(policy, project, source_id):
    """只解析本项目已授权的原单；业务有效性和重送规则交由锁内服务处理。"""
    row = related(policy, INCOME, SettlementFeedback.objects.all(), pk=positive_id(source_id),
                  project_id=project.pk, feedback_kind_code="SETTLEMENT")
    require_source_fields(policy, Ownership(department_id=project.department_id), row)
    return row


def source_evidence(policy, invoice):
    """发票保留首次采用的结算版本，即使原结算已发生后续更正仍可逐字段回查。"""
    source = invoice.settlement_feedback
    if not source or source.project_id != invoice.project_id or source.feedback_kind_code != "SETTLEMENT":
        return {}
    try:
        states = policy.read_fields(INCOME, "view", source)
    except PolicyDenied:
        return {}
    # 关联本身说明了该版本的项目、业务月和确认状态，不能借发票推断受限来源字段。
    if any(states[key] != "PLAIN" for key in ("project_id", "business_period_month", "status_code")):
        return {}
    evidence = {"settlement_feedback_id": source.pk}
    if states["settlement_no"] == "PLAIN":
        evidence["settlement_no"] = source.financial_record_key
    if states["revision_no"] == "PLAIN":
        evidence["settlement_revision_no"] = source.revision_no
    if states["settlement_amount"] == "PLAIN":
        evidence.update(suggested_gross_amount=invoice.suggested_gross_amount,
                        initial_adjustment_reason=invoice.initial_adjustment_reason)
    return evidence
