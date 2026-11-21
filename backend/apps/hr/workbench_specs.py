"""HR 工作台命令的必填与可选字段，权限目录、行提示和提交校验共同使用。"""

CATALOG_ACTIONS = {
    "edit": (("name",), ()), "disable": ((), ()), "enable": ((), ()), "delete": ((), ()),
}
DEPARTMENT_ACTIONS = {**CATALOG_ACTIONS, "reparent": ((), ("parent_id",))}
EMPLOYEE_ACTIONS = {
    "bind_account": (("account_id",), ("expected_account_id",)),
    "unbind_account": (("expected_account_id",), ()),
    "edit": (("full_name",), ()),
    "transfer": (("department_id", "position_id", "effective_on"), ("change_reason",)),
    "regularize": (("effective_on",), ("change_reason",)),
    "leave": (("left_on",), ("change_reason",)),
    "rehire": (("department_id", "position_id", "hired_on", "employment_type_code"), ()),
}
PAYROLL_ACTIONS = {"supplement": (("supplement_month", "adjustment_amount", "reason", "source_record_key"), ())}

ACTION_LABELS = {
    "bind_account":"绑定登录账号", "unbind_account":"解除账号绑定",
    "edit": "编辑", "disable": "停用", "enable": "启用", "delete": "删除误建记录", "reparent": "调整上级部门",
    "transfer": "调岗", "regularize": "转正", "leave": "办理离职", "rehire": "再入职", "supplement": "登记补差草稿",
}
