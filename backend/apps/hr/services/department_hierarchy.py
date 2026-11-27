"""按已获准查看的上下级关系，核对当前页部门的名称和层级。"""


def hierarchy_for_page(policy, rows):
    """为已通过分页与记录授权的部门补充可核对的层级，跨页祖先仍按自身权限读取。"""
    if not rows:
        return {}
    resource = "hr.department"
    links = dict(policy.departments_with_access(resource, "view", plain_fields=("parent_id",))
                 .values_list("pk", "parent_id"))
    parents = {links[row.pk] for row in rows if links.get(row.pk) is not None}
    names = dict(policy.departments_with_access(resource, "view", plain_fields=("name",))
                 .filter(pk__in=parents).values_list("pk", "name"))
    levels = {None: 0}
    result = {}
    for row in rows:
        if row.pk not in links:
            continue
        # 仅真正的根节点（parent_id 为 NULL）开始计级。隐藏、缺失或循环的链不猜级别。
        current = row.pk
        path, visited = [], set()
        while current not in levels and current in links and current not in visited:
            visited.add(current)
            path.append(current)
            current = links[current]
        level = levels.get(current)
        for dept_id in reversed(path):
            level = None if level is None else level + 1
            levels[dept_id] = level
        item = {}
        if levels.get(row.pk) is not None:
            item["hierarchy_level"] = levels[row.pk]
        if links[row.pk] in names:
            item["parent_name"] = names[links[row.pk]]
        result[row.pk] = item
    return result
