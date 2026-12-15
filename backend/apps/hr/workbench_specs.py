"""HR 工作台命令的必填与可选字段，权限目录、行提示和提交校验共同使用。"""

CATALOG_ACTIONS = {
    "edit": (("name",), ()), "disable": ((), ()), "enable": ((), ()), "delete": ((), ()),
}
DEPARTMENT_ACTIONS = {**CATALOG_ACTIONS, "reparent": ((), ("parent_id",))}
POSITION_ACTIONS = {**CATALOG_ACTIONS, "edit": ((), ("name", "default_grade_level"))}
# 登记入职和后续补录共用同一组业务字段，证件号码只接受替换写入。
ASSIGNMENT_PROFILE = ("job_title", "grade_code", "position_grade_level", "manager_employee_id")
PROBATION_PROFILE = ("probation_months", "probation_ends_on")
CONTACT_PROFILE = ("mobile", "home_address", "emergency_contact_name", "emergency_contact_phone")
PRIVATE_PROFILE = (*CONTACT_PROFILE, "identity_type_code", "identity_number")
VERIFIED_PROFILE = ("verified_birth_on", "verified_sex", "demographic_source_ref")
# 批量导入沿用既有列；依据核验须由经办人在单份档案上确认。
EMPLOYEE_PROFILE = (*ASSIGNMENT_PROFILE, *PROBATION_PROFILE, *PRIVATE_PROFILE, *VERIFIED_PROFILE)

EMPLOYEE_ACTIONS = {
    "bind_account": (("account_id",), ("expected_account_id",)),
    "unbind_account": (("expected_account_id",), ()),
    "withdraw_hire": (("change_reason",), ()),
    "edit": ((), ("full_name", "employee_no", *EMPLOYEE_PROFILE)),
    "transfer": (("department_id", "position_id", "effective_on"), ("position_grade_level", "change_reason")),
    "regularize": (("effective_on",), ("employee_no", "change_reason")),
    "leave": (("left_on",), ("change_reason",)),
    "rehire": (("department_id", "position_id", "hired_on", "employment_type_code"), ("position_grade_level",)),
}
EMPLOYEE_ACTIONS_WITHOUT_NUMBER = {
    action: (required, tuple(key for key in optional if key != "employee_no"))
    for action, (required, optional) in EMPLOYEE_ACTIONS.items()
}
PAYROLL_ACTIONS = {"supplement": (("supplement_month", "adjustment_amount", "reason", "source_record_key"), ())}

ACTION_LABELS = {
    "bind_account":"绑定登录账号", "unbind_account":"解除账号绑定", "withdraw_hire":"撤销误建入职",
    "edit": "编辑", "disable": "停用", "enable": "启用", "delete": "删除误建记录", "reparent": "调整上级部门",
    "transfer": "调岗", "regularize": "转正", "leave": "办理离职", "rehire": "再入职", "supplement": "登记补差草稿",
}
