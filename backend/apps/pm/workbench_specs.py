"""工作台项目维护动作及输入字段；范围仍使用各业务资源原有归属适配器。"""
from dataclasses import replace
from .transfer_declaration import with_transfer_actions

from apps.rbac.services.declarations import ActionSpec, FieldClass, FieldSpec


def command(label, required="", optional=""):
    return label, (tuple(required.split()), tuple(optional.split()))


# 健康灯在项目详情单独办理；项目列表的通用编辑动作不能直接修改生效灯色。
HEALTH_COMMANDS = {
    "propose_health": command("提报健康灯", "expected_revision_no proposed_health_code health_reason"),
    "approve_health": command("通过健康灯提报", "health_request_id"),
    "reject_health": command("驳回健康灯提报", "health_request_id health_review_note"),
}

SALES_ACTION = "register_sales_expense"
SALES_COMMAND = command("登记月度销售费用", "expense_month sales_expense sales_reference expense_version")

STATEMENT_ACTION = "register_brand_gsv"
STATEMENT_COMMAND = command("登记品牌对账 GSV", "statement_month statement_amount statement_reference statement_received statement_baseline")

PENALTY_ACTION = "register_project_penalty"
PENALTY_COMMAND = command("登记项目扣罚", "penalty_month project_penalty penalty_reference penalty_version")

CATALOG = {
    "client": {
        "edit": command("编辑客户", "name", "short_name"),
        "disable": command("停用客户"), "enable": command("启用客户"), "delete": command("删除未使用客户"),
    },
    "room": {
        "edit": command("编辑直播间", "name"),
        "disable": command("停用直播间"), "enable": command("启用直播间"), "delete": command("删除未使用直播间"),
    },
    "project": {
        "edit": command("变更项目资料", "name expected_revision_no effective_at change_reason"),
        "roster": command("调整项目人员", "effective_on leader_id host_ids change_reason"),
        "terms": command("变更收费条款", "effective_on base_service_fee commission_rate change_reason"),
        "settlement_terms": command("登记结款条件", "effective_on settlement_rate base_service_fee plan_version change_reason"),
        "invoice_terms": command("登记合同开票税率", "effective_on invoice_tax_rate plan_version change_reason"),
        "collection_plan": command("登记预计回款日", "effective_on expected_collection_on plan_version change_reason"),
        "end": command("结束项目", "expected_revision_no ends_on change_reason"),
    },
    "project_room": {
        "replace": command("更换直播间", "replacement_room_id effective_on change_reason"),
        "end": command("结束绑定", "effective_on change_reason"),
    },
    "member": {
        "replace": command("调整成员", "employee_id role_code effective_on change_reason"),
        "end": command("结束绑定", "effective_on change_reason"),
    },
    "shift": {
        "edit": command("调整排班", "base_revision_no planned_start_at planned_end_at change_reason"),
        "replace_person": command("更换已发布班次人员", "base_revision_no previous_employee_id change_reason", "host_id second_host_id control_id"),
        "cancel": command("取消排班", "base_revision_no change_reason"),
        "approve": command("通过改班申请", "pending_change_id review_note"),
        "reject": command("驳回改班申请", "pending_change_id review_note"),
    },
    "reading": {
        "edit": command("更正草稿", "correction_reason", "gmv ad_spend gsv"),
        "revise": command("建立更正版本", "correction_reason", "gmv ad_spend gsv"),
        "void": command("作废草稿", "change_reason"),
    },
    "month_metric": {"recalculate": command("复核并确认新版本", "change_reason", "gsv_source_id")},
    "month_result": {"recalculate": command("复核并确认新版本", "change_reason")},
}
LABELS = {
    "penalty_month": "项目扣罚业务月", "project_penalty": "项目月扣罚",
    "penalty_reference": "项目扣罚登记依据", "penalty_version": "项目扣罚来源版本",
    "estimate_before_penalty": "扣罚前结款预估", "estimate_after_penalty": "扣罚后预估收入",
    "expense_month": "销售费用业务月", "sales_expense": "项目月销售费用",
    "sales_reference": "销售费用登记依据", "expense_version": "月度费用来源版本",
    "settlement_rate": "合同结款率", "settlement_preview": "当月结款预估",
    "invoice_tax_rate": "合同开票税率", "expected_collection_on": "业务月预计回款日",
    "plan_version": "收入约定基线版本",
    "proposed_health_code": "提报灯色", "health_reason": "健康灯提报原因", "health_request_id": "健康灯提报编号",
    "health_review_note": "健康灯驳回原因", "health_review_status": "健康灯复核状态",
    "health_proposed_at": "提报时间", "health_reviewed_at": "复核时间", "health_applied_revision": "生效项目版本",
    "statement_month":"对账归属月", "statement_amount":"品牌确认最终 GSV", "statement_reference":"品牌账单号及版本",
    "statement_received":"收单日期", "statement_baseline":"核对的月报记录",
    "source_document":"原单及行号",
    "status_code":"状态", "is_active":"启用状态", "expected_revision_no":"当前项目版本",
    "base_revision_no":"当前排班版本", "pending_change_id":"待审申请编号", "review_note":"审核说明",
    "effective_at":"生效时间", "effective_on":"生效日期", "ends_on":"项目结束日期",
    "change_reason":"变更依据", "correction_reason":"更正原因", "gsv_source_id":"采用的确认 GSV 版本编号",
    "source_summary":"采用来源", "source_version":"依据版本", "revision_no":"记录版本",
    "review_summary":"来源复核结果", "replacement_room_id":"新直播间", "previous_employee_id":"原排班人员",
}
DISPLAY = {
    "client":("status_code",), "room":("is_active",), "member":("status_code",), "project_room":("status_code",),
    "reading":("revision_no",),
    "project":("settlement_preview","estimate_before_penalty","estimate_after_penalty","health_review_status","health_proposed_at","health_reviewed_at","health_applied_revision"),
    "month_metric":("source_summary","source_version","review_summary"),
    "month_result":("source_summary","source_version","review_summary","source_document"),
}


def specs(key):
    return {action: entry[1] for action, entry in CATALOG[key].items()}


def extend(resource):
    """为动作声明独立授权，包括写表单中只用于乐观并发检查的版本号。"""
    commands = CATALOG[resource.key]
    if resource.key == "project":
        commands = {**commands, **HEALTH_COMMANDS, SALES_ACTION: SALES_COMMAND, PENALTY_ACTION: PENALTY_COMMAND,
                    STATEMENT_ACTION: STATEMENT_COMMAND}
    writes = {field for _, (required, optional) in commands.values() for field in required + optional}
    fields = {f.key:f for f in resource.fields}
    if any(not fields[key].writable for key in writes & fields.keys()):
        raise ValueError(f"{resource.key} 行动作须用独立输入字段，不能改变原字段写权限。")
    for key in sorted(writes.union(DISPLAY.get(resource.key, ())) - fields.keys()):
        fields[key] = FieldSpec(key, LABELS[key], FieldClass.CONTROLLED, writable=key in writes,
                                is_sensitive=key in {"project_penalty", "penalty_reference", "statement_amount", "statement_reference"})
    state_rules = {
        "client":"删除前检查业务引用，启停校验当前状态。",
        "room":"删除前检查业务引用，停用前结束有效房间绑定。",
        "project":"项目须存续，属性更正及结束须基于当前项目版本。",
        "project_room":"绑定须在所选生效日有效，保留历史与已有实播。",
        "member":"人员关系须在生效日有效，结束后的排班和实播须先处理。",
        "shift":"按排班基线、待审申请和历史改班时限校验。",
        "reading":"草稿须为最新版本，已确认读数更正须引用当前有效确认。",
        "month_metric":"采用已齐备的经营数据生成新的确认版本。",
        "month_result":"以当前月结及已确认有效来源复核。",
    }
    actions = tuple(ActionSpec(key, label, allows_write=bool(req or opt), state_rule=state_rules[resource.key])
                    for key,(label,(req,opt)) in commands.items())
    return with_transfer_actions(replace(resource, fields=tuple(fields.values()), actions=resource.actions + actions))
