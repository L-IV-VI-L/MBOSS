"""以原单科目、凭据主体和费用所属月确定经营报表明细。模板列取自经营管理报表。"""
from dataclasses import dataclass, replace
from functools import lru_cache
from hashlib import sha256

from django.core.exceptions import ValidationError

from ..models import ManualExpense, OperatingExpenseMapping, ReimbursementCategory, ReimbursementSubcategory
from .operating_expense_sources import normalized_voucher


ITEMS = {
    "BUSINESS_COST":("主营业务成本","主营业务成本"), "LABOR_COST":("人工成本","人工成本"),
    "EQUIPMENT":("管理费用","设备采购"), "TRAVEL":("管理费用","差旅费用"),
    "ENTERTAINMENT":("管理费用","招待费用"), "RENT_UTILITIES_RENOVATION":("管理费用","房租水电及装修"),
    "BENEFITS":("管理费用","福利及补贴"), "OFFICE":("管理费用","办公费"),
    "LIVE_PROPS_PURCHASE":("管理费用","直播及道具采购"), "MANAGEMENT_OTHER":("管理费用","其他费用"),
    "DOUYIN_ADS":("销售费用","千川投流"), "SALES_OTHER":("销售费用","其他"),
    "HANDLING_FEE":("财务费用","手续费"), "FINANCIAL_INTEREST":("财务费用","财务利息"),
    "TAX_SURCHARGE":("营业税金及附加","营业税金及附加"), "NON_OPERATING":("营业外支出","营业外支出"),
}
GROUP_ITEMS = {"LABOR":"LABOR_COST","BUSINESS":"BUSINESS_COST","TAX":"TAX_SURCHARGE","NON_OPERATING":"NON_OPERATING"}
ALIASES = {"RENT_UTILITIES":"RENT_UTILITIES_RENOVATION","LIVE_SUPPLIES":"LIVE_PROPS_PURCHASE"}


def template_item(kind, category):
    if kind == "manual":
        return category[0] if category[0] in ITEMS else None
    group, detail = category
    if group in GROUP_ITEMS:
        return GROUP_ITEMS[group]
    if detail == "OTHER":
        return {"MANAGEMENT":"MANAGEMENT_OTHER","SALES":"SALES_OTHER"}.get(group)
    target = ALIASES.get(detail, detail)
    if target in ITEMS and ITEMS[target][0] == ReimbursementCategory(group).label:
        return target
    return None


def source_catalog():
    """历史报销允许任意已登记的两级科目组合，无法直接对应的组合显示待归类。"""
    choices = {}
    for subject in ManualExpense.Subject:
        choices["manual:"+subject.value] = {"kind":"manual","group":"经营费用补录","label":subject.label,
                                             "default":template_item("manual",(subject.value,))}
    for group in ReimbursementCategory:
        for detail in ReimbursementSubcategory:
            choices[":".join(("reimbursement",group.value,detail.value))] = {
                "kind":"reimbursement","group":group.label,"label":detail.label,
                "default":template_item("reimbursement",(group.value,detail.value))}
    return choices


CATALOG = source_catalog()


def entity_key(name):
    return sha256(normalized_voucher(name).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Decision:
    item: str | None
    record: OperatingExpenseMapping | None

    def label(self):
        title = " · ".join(dict.fromkeys(ITEMS[self.item])) if self.item else "待归类"
        suffix = f"配置 #{self.record.pk} · 第 {self.record.revision_no} 版" if self.record else "报表模板"
        return f"{title}（{suffix}）"


class MonthMappings:
    """一次读取月份适用的所有配置。查询工作台和正式归集调用同一取数逻辑。"""

    def __init__(self, entity, month):
        self.month = month
        self.rules = {}
        versions = OperatingExpenseMapping.objects.filter(entity_key=entity_key(entity), effective_month__lte=month)
        for version in versions.order_by("source_key","-effective_month","-revision_no"):
            self.rules.setdefault(version.source_key,version)

    def decision(self, source):
        record = self.rules.get(source)
        if record:
            return Decision(record.item_code or None,record)
        return Decision(CATALOG.get(source,{}).get("default"),None)

    def item_for(self, kind, category, month):
        if month != self.month:
            raise ValueError("费用与科目映射的月份不一致")
        return self.decision(":".join((kind,*category))).item


def receipt_entity(payment):
    """主体取自付款采用的终审快照；历史单缺少主体时交给报表列为待核。"""
    snapshot = payment.approval.snapshot
    value = snapshot.get("company_name") if isinstance(snapshot,dict) else None
    return value if isinstance(value,str) else ""


def assigned_evidence(*, entity, period_month, reimbursements, manual_versions):
    """将已获准查看的凭据按发生月映射，返回实际采用的配置版本和跨入口核对结果。"""
    from .operating_expense_sources import collect_expense_evidence
    normalized = normalized_voucher(entity)
    cash = [p for p in reimbursements if normalized_voucher(receipt_entity(p)) == normalized]
    manuals = [r for r in manual_versions if normalized_voucher(r.entity_name) == normalized]
    @lru_cache
    def configured(month):
        return MonthMappings(entity,month)
    originals = collect_expense_evidence(period_month=period_month,reimbursements=cash,manual_versions=manuals,
        map_item=lambda kind,category,month:configured(month).item_for(kind,category,month))
    result = []
    for row in originals:
        decision = configured(row.period_month).decision(":".join((row.source_kind,*row.original_category)))
        result.append(replace(row,mapping_id=decision.record.pk if decision.record else None))
    return tuple(result)


def publish(entity, source, month, item, reason, expected, key, actor):
    """调用方持有控制面事务锁。按主体和来源版本校验，迟到的请求不能覆盖新决定。"""
    if not isinstance(source,str) or source not in CATALOG or (item is not None and (not isinstance(item,str) or item not in ITEMS)):
        raise ValidationError("请选择可用的原科目和报表项目。")
    if not isinstance(expected,int) or isinstance(expected,bool) or expected < 0:
        raise ValidationError("请先查询原科目的当前版本。")
    values = dict(entity_name=entity,entity_key=entity_key(entity),source_key=source,effective_month=month,
                  item_code=item or "",reason=reason)
    replay = OperatingExpenseMapping.objects.filter(request_key=key).first()
    if replay:
        if (replay.created_by_id != actor.pk or replay.revision_no != expected+1
                or any(getattr(replay,field) != value for field,value in values.items())):
            raise ValidationError("同一请求编号已用于其他配置。")
        return replay, False
    latest = OperatingExpenseMapping.objects.filter(entity_key=values["entity_key"],source_key=source).order_by("-revision_no").first()
    if (latest.revision_no if latest else 0) != expected:
        raise ValidationError("归类配置已更新，请重新查询再保存。")
    return OperatingExpenseMapping.objects.create(**values,revision_no=expected+1,request_key=key,created_by=actor,updated_by=actor), True
