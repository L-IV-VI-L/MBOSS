"""内置岗位的固定清单。仅定义业务权限，不生成账号、部门、人员或任何业务数据。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Access:
    """一项资源的可见字段和可办动作。菜单和动作分别声明，关联查询可不出菜单。"""

    resource: str
    actions: str = ""
    scope: str = "DEPT"
    menu: bool = True
    read: str | None = None
    write: str | None = None


@dataclass(frozen=True)
class Job:
    """编码固定，名称只供显示。专项角色与岗位使用相同的授权引擎。"""

    code: str
    name: str
    description: str
    resources: tuple[Access, ...]
    special: bool = False
    # 系统全功能角色只扩展指定业务模块。resources 中仅列其他模块的只读依赖。
    system: str | None = None


# 以字段名冻结本版权限。新增业务字段不能随目录刷新自动到达已有岗位。
# 每行的两组字段分别为只读、可用于写入。写入还需选择相应动作并通过业务校验。
FIELDS = {
    "hr.department": (
        "is_active",
        "code name parent_id",
    ),
    "hr.position": (
        "is_active",
        "code name department_id default_grade_level",
    ),
    "hr.performance_adjustment": (
        "result_id business_month result_kind result_version original_amount",
        "",
    ),
    "hr.employee": (
        "employee_id position_name regularized_on leave_reason",
        "employee_no full_name hired_on department_id position_id employment_type_code left_on effective_on "
        "change_reason job_title grade_code position_grade_level manager_employee_id probation_months "
        "probation_ends_on",
    ),
    "hr.attendance_month": (
        "employee_name employee_no revision_no supersedes_id status_code feishu_evidence",
        "assignment_id period_month unit_code required_units credited_units rest_units source_reference "
        "adjustment_reason",
    ),
    "hr.wage_standard": (
        "",
        "standard",
    ),
    "hr.social_bill": (
        "",
        "bill",
    ),
    "hr.project_plan": (
        "project_id project_room_id role_code plan_version_id month_result",
        "member_id plan_name valid_from valid_to scheme sample expected period_month settlement_feedback_id "
        "salary_employee_ids coverage_note version reason",
    ),
    "hr.commission_scheme": (
        "",
        "plan_name basis rule manual_adjustment",
    ),
    "hr.scheme_choice": (
        "",
        "scheme_id project_id audience employee_id",
    ),
    "hr.achievement": (
        "project_name employee_name positions roles personal_gsv roi attendance rank",
        "",
    ),
    "hr.wage_entry": (
        "employee_name status_code confirmed_at revision_no supersedes_id",
        "period_month assignment_id entry_kind entry_amount source_record_key reason",
    ),
    "hr.payroll_run": (
        "employee_name department_name batch_code batch_revision gross_confirmed_at confirmed_at "
        "gross_amount net_amount status_code attendance_id wage_sources",
        "period_month assignment_id performance_ids adjustment_ids performance_merge_basis social_input_id "
        "tax_input_id tax_amount source_record_key change_reason",
    ),
    "hr.employee_cost": (
        "period_month revision_no employee_name status_code incomplete_reason cost_amount",
        "payroll_record_ids social_input_id prior_cost_id change_reason",
    ),
    "hr.payroll": (
        "period_month batch_code batch_revision employee_no employee_name department_name currency_code "
        "net_amount confirmed_at gross_amount personal_social_amount tax_amount business_period_start "
        "business_period_end batch_kind_code payroll_lines supplements",
        "supplement_month adjustment_amount reason source_record_key",
    ),
    "pm.client": (
        "client_code status_code",
        "name short_name",
    ),
    "pm.room": (
        "external_room_key is_active",
        "room_code name",
    ),
    "pm.project": (
        "project_code status_code health_code estimate_after_penalty estimate_before_penalty "
        "health_applied_revision health_proposed_at health_review_status health_reviewed_at "
        "settlement_preview transfer_from transfer_to transfer_status transfer_reviewed_at "
        "transfer_applied_at transfer_submitted_at",
        "client_id department_id name starts_on room_ids leader_id host_ids target_month target_gsv "
        "target_settlement target_roi base_service_fee commission_rate commission_amount commission_note "
        "ends_on opening_status assessment_note change_reason effective_at effective_on "
        "expected_collection_on expected_revision_no expense_month expense_version health_reason "
        "health_request_id health_review_note invoice_tax_rate penalty_month penalty_reference "
        "penalty_version plan_version project_penalty proposed_health_code sales_expense sales_reference "
        "settlement_rate statement_amount statement_baseline statement_month statement_received "
        "statement_reference transfer_id target_department_id transfer_effective_on transfer_reason "
        "transfer_review_note",
    ),
    "pm.project_room": (
        "project_id room_id valid_from valid_to status_code",
        "change_reason effective_on replacement_room_id",
    ),
    "pm.member": (
        "status_code",
        "project_id project_room_id employee_id role_code valid_from valid_to change_reason effective_on",
    ),
    "pm.shift": (
        "status_code",
        "project_room_id shift_code business_date planned_start_at planned_end_at host_id second_host_id "
        "control_id host_share_percent second_host_share_percent base_revision_no change_reason "
        "pending_change_id previous_employee_id review_note",
    ),
    "pm.reading": (
        "project_id status_code revision_no",
        "project_room_id business_date captured_at gmv ad_spend gsv change_reason correction_reason",
    ),
    "pm.month_metric": (
        "project_id period_month revision_no requires_source_review project_name department_name total_gmv "
        "total_ad_spend final_gsv implied_refund_rate live_duration_seconds source_record_key "
        "source_line_key review_summary source_summary source_version",
        "change_reason gsv_source_id",
    ),
    "pm.month_result": (
        "project_id period_month revision_no requires_source_review project_name department_name grade_code "
        "result_basis_code income_basis_code selected_income_amount business_cost labor_cost management_cost "
        "sales_expense total_cost profit_amount review_summary source_document source_summary source_version",
        "change_reason",
    ),
    "pm.live_session": (
        "status_code revision_no supersedes_id",
        "project_room_id business_date actual_start_at actual_end_at planned_shift_id correction_reason "
        "funnel_source",
    ),
    "pm.participant": (
        "employee_id role_code status_code revision_no supersedes_id",
        "session_id member_id joined_at left_at performance_share correction_reason",
    ),
    "pm.live_interval": (
        "status_code revision_no supersedes_id",
        "session_id interval_start_at interval_end_at gmv ad_spend source_reference correction_reason",
    ),
    "pm.attribution": (
        "status_code revision_no supersedes_id",
        "participant_id session_metric_id personal_gmv personal_gsv personal_ad_spend source_reference "
        "correction_reason",
    ),
    "pm.role_month_basis": (
        "",
        "facts note",
    ),
    "pm.close_review": (
        "project_name income_basis labor_basis expense_basis source_issue",
        "period_month source_digest cost_scope sales_treatment business_expense_ids management_expense_ids "
        "sales_expense_ids base_result_id change_reason base_cost expense_percent cost_reference "
        "finance_version",
    ),
    "pm.monthly_target": (
        "project_name revision_no status_code is_effective supersedes_id submitted_on confirmed_at "
        "budget_rule daily_breakdown",
        "project_id period_month target_gsv target_settlement target_roi change_reason",
    ),
    "pm.schedule_release": (
        "project_name revision_no published_at",
        "project_id date_from date_to shift_revisions publish_note",
    ),
    "pm.host_report": (
        "employee_id employee_name employment_type business_date project_name department_name live_hours "
        "segment_count personal_gmv hourly_gmv hourly_rank coverage",
        "employment_group work_type_evidence expected_revision_no",
    ),
    "pm.revenue_board": (
        "period_month project_id project_name department_name project_status settlement_no recognized_income",
        "",
    ),
    "pm.self_gsv": (
        "segment registration",
        "before after screenshot",
    ),
    "finance.invoice_application": (
        "history",
        "project_id buyer amount wanted_on invoice_no note recipient channel",
    ),
    "finance.payment_queue": (
        "summary",
        "planned_on account_ref",
    ),
    "finance.cash_day": (
        "summary",
        "account_ref day opening bank_balance note amount reference",
    ),
    "finance.manual_expense": (
        "revision_no supersedes_id status_code department_name project_name operating_mapping",
        "entity_name voucher_no voucher_line period_month expense_subject amount bearer_code project_id "
        "department_id source_reference correction_reason project_detail rent_rooms reimbursement_payment_id",
    ),
    "finance.bank_entry": (
        "claimed remaining claims",
        "department_id account_ref bank_reference payer occurred_at amount project_id",
    ),
    "finance.receivable": (
        "balance age_days overdue_days aging_bucket status_code movements kind corrections",
        "project_id receivable_no amount recognized_on due_on source_record_key settlement_feedback_id "
        "receipt_id effective_on allocation_id refund_id correction_reason corrected_amount",
    ),
    "finance.receipt": (
        "status_code revision_no",
        "project_id financial_record_key collection_amount business_period_month settlement_period_month "
        "occurred_at correction_reason",
    ),
    "finance.reimbursement": (
        "status_code total_amount approval_history approval_round payment_history approval_id "
        "applicant_name_snapshot department_name_snapshot assignment expense_input_id expense_allocation_id "
        "operating_mapping",
        "company_name department_id applicant_id reimbursement_date voucher_no attachment_count "
        "over_budget_reason lines line_category_code line_subcategory_code line_amount line_project_id "
        "line_description line_invoice_count line_remark line_month_reimbursement_total line_month_budget "
        "line_used_budget correction_reason approved_line_no paid_on payment_reference paid_amount "
        "expense_category_code payment_line_id project_id share_amount",
    ),
    "finance.invoice": (
        "client_id buyer_name status_code revision_no feedback_id original_name confirmed_at "
        "exception_origin_id exception_kind cancellation_feedback_id correction_deadline settlement_no "
        "settlement_revision_no suggested_gross_amount remaining_invoice_amount",
        "project_id business_period_month settlement_period_month issued_on subject_code issuer_name "
        "invoice_type invoice_code invoice_no gross_amount net_amount tax_amount source_record_key "
        "correction_reason original_file exception_voucher cancellation_on settlement_feedback_id "
        "initial_adjustment_reason",
    ),
    "finance.income": (
        "revision_no supersedes_id status_code",
        "project_id settlement_no business_period_month settlement_period_month settled_at "
        "recognized_income_amount settlement_amount net_settlement_amount source_reference correction_reason",
    ),
    "finance.reconciliation": (
        "project_name period_month month_income month_invoiced month_cash month_applied closing_balance "
        "received_unbilled",
        "",
    ),
    "finance.project_income": (
        "period_month department_name project_name project_code planned_gsv actual_gsv planned_settlement "
        "actual_settlement penalty_amount recognized_income income_status received_amount remaining_amount "
        "payment_status evidence invoice_status effective_invoice_amount remaining_invoice_amount "
        "independent_invoice_amount ad_spend_amount operating_income_amount",
        "",
    ),
    "finance.project_labor": (
        "period_month project_name revision_no selected_income_amount labor_cost labor_percent "
        "requires_source_review",
        "",
    ),
}


def dependency(resource, read=None, *, scope="DEPT"):
    """关联查询只授读权限，不额外开放页面。"""
    return Access(resource, scope=scope, menu=False, read=read)


STAFF = "employee_id employee_no full_name hired_on left_on department_id position_id position_name"
PROJECT = "name project_code department_id starts_on ends_on status_code"
FINANCE_PROJECT = (PROJECT + " client_id target_month target_gsv target_settlement base_service_fee commission_rate invoice_tax_rate settlement_rate "
                   "effective_on plan_version expected_collection_on project_penalty penalty_month penalty_reference penalty_version")
DIRECTORIES = (
    dependency("hr.department"), dependency("hr.employee", STAFF),
    dependency("pm.room", "name room_code is_active", scope="ALL"),
)
PERSONAL = (
    Access("pm.shift", scope="SELF"), Access("pm.self_gsv", "create", "SELF"),
    Access("pm.live_session", scope="SELF"), Access("pm.participant", scope="SELF"),
)
PROJECT_SOURCES = (
    Access("pm.project", read=PROJECT + " host_ids leader_id room_ids"),
    dependency("pm.project_room"), dependency("pm.member"), dependency("pm.attribution"),
    dependency("pm.participant"), dependency("pm.live_session"), dependency("pm.live_interval"),
    dependency("pm.month_metric"), dependency("pm.monthly_target"), dependency("pm.role_month_basis"),
    dependency("pm.self_gsv"), dependency("finance.income"),
)

# 既有岗位的冻结字段只用于关联查询，跨系统依赖不授菜单和写权。
def source(resource, fields=None):
    """只选择明确列出的来源字段。未另列时沿用已核验的原岗位字段清单。"""
    return dependency(resource, fields if fields is not None else " ".join(FIELDS[resource]), scope="ALL")


# 部门树、账号关联、撤销入职会影响平台身份和访问范围，继续由超级管理员办理。
CONTROL_ACTIONS = {
    "hr.department": frozenset({"disable", "enable", "delete", "reparent"}),
    "hr.employee": frozenset({"bind_account", "unbind_account", "withdraw_hire"}),
}

SYSTEM_JOBS = (
    Job("job_full_hr", "人力资源全功能",
        "全公司 · 部门岗位建档、员工导入与任职、出勤、绩效、薪资和个税。可查看敏感人事与工资数据。", (
            source("pm.project", PROJECT + " leader_id host_ids room_ids"),
            source("pm.room", "name room_code is_active"), source("pm.project_room"), source("pm.member"),
            source("pm.participant"), source("pm.attribution"), source("pm.live_session"), source("pm.live_interval"),
            source("pm.month_metric"), source("pm.monthly_target"), source("pm.role_month_basis"),
            source("pm.self_gsv"), source("pm.month_result", "project_id period_month revision_no profit_amount labor_cost"),
            source("finance.income"),
        ), system="hr"),
    Job("job_full_finance", "财务管理全功能",
        "全公司 · 结算、开票、收付款、报销审批、资金核对、成本和财务报表。包含付款办理权限。", (
            source("hr.department"), source("hr.employee", STAFF + " effective_on"),
            source("hr.employee_cost", "status_code revision_no"),
            source("pm.project", FINANCE_PROJECT), source("pm.month_metric"), source("pm.monthly_target"),
            source("pm.month_result"), source("pm.labor_share", "allocated_amount allocation_batch_id needs_review"),
        ), system="finance"),
    Job("job_full_pm", "项目管理全功能",
        "全公司 · 项目及直播间、排班实播、经营数据、人工分摊、项目月结和利润分析。", (
            source("hr.department"), source("hr.employee", STAFF + " effective_on employment_type_code"),
            source("hr.employee_cost", "period_month revision_no employee_name status_code cost_amount"),
            source("finance.income"), source("finance.settings", "cost_month performance_month revision"),
            source("finance.manual_expense",
                   "entity_name voucher_no voucher_line period_month expense_subject amount bearer_code project_id "
                   "project_name department_name revision_no status_code"),
            source("finance.reimbursement",
                   "company_name department_id reimbursement_date voucher_no line_project_id line_amount "
                   "line_category_code line_subcategory_code paid_on paid_amount project_id share_amount status_code"),
        ), system="pm"),
)


JOBS = (
    Job("job_control", "场控", "仅本人 · 查班次和经营区间，登记上下班、交接和更正读数。需绑定员工。", (
        *PERSONAL, Access("pm.live_interval", scope="SELF"),
    )),
    Job("job_host", "主播", "仅本人 · 查排班与参与段，登记直播业绩，核对个人归因。需绑定员工。", (
        *PERSONAL, Access("pm.attribution", scope="SELF"),
    )),
    Job("job_operations", "项目运营", "本部门 · 建项目、排班发布、换人申请、直播数据和运营核准。客户和直播间目录只读。", (
        *DIRECTORIES, dependency("pm.client", "name short_name client_code status_code", scope="ALL"),
        Access("pm.project", "create edit roster propose_health propose_transfer",
               read=("client_id department_id project_code name starts_on ends_on status_code room_ids leader_id host_ids "
                     "target_month target_gsv target_settlement target_roi base_service_fee commission_rate "
                     "commission_amount commission_note opening_status assessment_note health_code change_reason "
                     "effective_at effective_on expected_revision_no expense_month expense_version "
                     "health_applied_revision health_proposed_at health_reason health_review_status health_reviewed_at "
                     "plan_version proposed_health_code sales_expense sales_reference settlement_preview statement_amount "
                     "statement_baseline statement_month statement_received statement_reference target_department_id "
                     "transfer_from transfer_to transfer_effective_on transfer_reason transfer_status "
                     "transfer_reviewed_at transfer_submitted_at"), write=("client_id department_id name starts_on room_ids leader_id host_ids target_month target_gsv "
                       "target_settlement target_roi base_service_fee commission_rate commission_amount commission_note "
                       "opening_status assessment_note change_reason effective_at effective_on expected_revision_no "
                       "health_reason plan_version proposed_health_code target_department_id transfer_effective_on transfer_reason")),
        Access("pm.project_room", "replace end"), Access("pm.member", "create replace end"),
        Access("pm.shift", "create edit replace_person cancel"),
        Access("pm.schedule_release", "create republish"), Access("pm.monthly_target", "create revise"),
        Access("pm.live_session", "create confirm revise"), Access("pm.participant", "create confirm revise"),
        Access("pm.live_interval", "create confirm revise"), Access("pm.attribution", "create confirm revise"),
        Access("pm.reading", "create confirm edit revise"), Access("pm.self_gsv", "review"),
        Access("pm.month_metric", "recalculate"), Access("pm.host_report"),
    )),
    Job("job_manager", "部门经理", "本部门 · 审核换人、健康灯和业绩，查看项目成本与利润汇总。无个人工资。", (
        *DIRECTORIES,
        Access("pm.project", "approve_health reject_health approve_transfer reject_transfer "
               "register_project_penalty register_brand_gsv register_sales_expense",
               write="health_request_id health_review_note transfer_id transfer_review_note project_penalty penalty_version "
                     "penalty_month penalty_reference expense_month expense_version sales_expense sales_reference "
                     "statement_amount statement_baseline statement_month statement_received statement_reference"),
        Access("pm.project_room"), Access("pm.member"), Access("pm.shift", "approve reject", write="pending_change_id review_note base_revision_no"),
        Access("pm.schedule_release"), Access("pm.live_session"), Access("pm.participant"),
        Access("pm.live_interval"), Access("pm.attribution"), Access("pm.self_gsv", "confirm_duty_gsv"),
        Access("pm.month_metric"), Access("pm.monthly_target", "confirm"), Access("pm.host_report"),
        Access("pm.role_month_basis", "confirm", menu=False), Access("pm.month_result"), Access("pm.revenue_board"),
        dependency("finance.income"), Access("finance.project_labor"),
    )),
    Job("job_hr", "HR 人事", "本部门 · 岗位、员工入转调离、出勤登记和确认。无工资、身份证明文或账号管理。", (
        Access("hr.department"), Access("hr.position", "create edit disable enable"),
        Access("hr.employee", "create edit transfer regularize leave rehire"),
        Access("hr.attendance_month", "create confirm revise"),
    )),
    Job("job_accounting", "财务会计", "本部门 · 结算、开票登记、应收、成本和项目报表。开票确认、付款和公司报表需另行授权。", (
        dependency("hr.department"), dependency("pm.client", "name short_name client_code", scope="ALL"),
        Access("pm.project", read=FINANCE_PROJECT), Access("pm.month_metric"), dependency("pm.monthly_target"),
        Access("pm.month_result"), Access("pm.revenue_board"), Access("pm.close_review", "register_cost",
               write="period_month base_cost expense_percent cost_reference finance_version"),
        Access("finance.income", "create confirm revise"), Access("finance.invoice", "create update"),
        Access("finance.invoice_application", "return_request"),
        Access("finance.receivable", "create edit confirm"), dependency("finance.receipt"),
        Access("finance.project_income"), Access("finance.reconciliation"),
        Access("finance.manual_expense", "create revise"), Access("finance.project_labor"),
    )),
    Job("job_payroll", "薪酬绩效", "本部门 · 核对已发布方案并确认月度绩效，办理工资、社保和人员成本。全局方案库只读。", (
        dependency("hr.department"), dependency("pm.room", "name", scope="ALL"), *PROJECT_SOURCES,
        Access("hr.employee", read=STAFF + " effective_on employment_type_code"),
        Access("hr.commission_scheme", scope="ALL"), dependency("hr.scheme_choice"),
        Access("hr.project_plan", "review_month", menu=False,
               write="member_id period_month settlement_feedback_id salary_employee_ids coverage_note version reason"),
        dependency("hr.performance_adjustment"),
        Access("hr.achievement"), Access("hr.attendance_month"), Access("hr.wage_standard", "create confirm"),
        Access("hr.social_bill", "create confirm", menu=False),
        Access("hr.wage_entry", "create confirm revise"),
        Access("hr.payroll_run", "create confirm_gross confirm_net revise",
               write="period_month assignment_id performance_ids adjustment_ids performance_merge_basis social_input_id tax_input_id change_reason"),
        Access("hr.employee_cost", "create confirm_cost"), Access("hr.payroll"),
    ), special=True),
    Job("job_tax", "个税回填", "本部门 · 核对已确认应发并登记个税。不可修改工资标准或确认实发。", (
        Access("hr.payroll_run", "register_tax",
               read="period_month employee_name batch_code batch_revision gross_amount gross_confirmed_at confirmed_at tax_input_id tax_amount status_code",
               write="tax_amount source_record_key"),
    ), special=True),
    Job("job_cashier", "出纳收付", "本部门 · 登记回款、认领流水、核销与支付已批准款项，核对日终余额。无审批权。", (
        dependency("pm.project", PROJECT), dependency("hr.department"),
        Access("finance.receipt", "create confirm"), Access("finance.bank_entry", "create claim"),
        Access("finance.receivable", "allocate", write="receipt_id amount effective_on"),
        Access("finance.reimbursement", "pay_line",
               write="approved_line_no paid_on payment_reference paid_amount expense_category_code"),
        Access("finance.payment_queue", "schedule pay"), Access("finance.cash_day", "create reconcile"),
    ), special=True),
    *SYSTEM_JOBS,
)
JOB_CODES = frozenset(job.code for job in JOBS)
