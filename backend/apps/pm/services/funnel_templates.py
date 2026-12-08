"""以具名模板的同场人数计算四段转化；跨场加总分子分母，逐场列出采用的来源。"""
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from django.core.exceptions import ValidationError
from apps.pm.metrics_models import MetricDefinition


STAGES = {
    "exposed":("直播间曝光人数","直播曝光人数"), "watched":("直播间观看人数","直播观看人数","观看人数","看播人数"),
    "product_seen":("商品曝光人数","直播间商品曝光人数"), "clicked":("商品点击人数","直播间商品点击人数"),
    "ordered":("生单人数","创建订单人数","提单人数","下单人数"), "paid":("成交人数","支付人数","直播间成交人数"),
}
TEMPLATES = {
    "EXPOSURE_UV1":("曝光至成交（人数）",("exposed","watched","product_seen","clicked","paid")),
    "ORDER_UV1":("观看至生单、成交（人数）",("watched","product_seen","clicked","ordered","paid")),
}


def templates():
    return [{"key":key,"name":name,"stages":[{"code":"mboss_uv_"+stage,"label":STAGES[stage][0],
             "aliases":list(STAGES[stage])} for stage in stages]} for key,(name,stages) in TEMPLATES.items()]


def validate_template(template, fields):
    if template not in TEMPLATES:
        raise ValidationError("请选择已有的 UV 漏斗口径。")
    allowed = {"mboss_uv_"+code for code in TEMPLATES[template][1]}
    definitions = MetricDefinition.objects.in_bulk([f["metric_definition_id"] for f in fields if f["metric_definition_id"]])
    for field in fields:
        definition = definitions.get(field["metric_definition_id"])
        if definition is None or not definition.metric_code.startswith("mboss_uv_"):
            continue
        if (definition.metric_code not in allowed or definition.definition_version != "UV1"
                or definition.value_kind_code != "INTEGER" or definition.unit_code != "人"):
            raise ValidationError("所选标准人数指标与漏斗模板不匹配。")
        if ("次" in field["raw_label"] or "订单数" in field["raw_label"] or
                field.get("raw_unit") not in (None,"","人","万人","亿人") or
                (field.get("value") not in ("",None) and int(field["value"]) < 0)):
            raise ValidationError("各阶段应采用非负人数。次数、订单数和百分比请保留为原始行。")


def conversions(counts):
    """每一段明确前一层作为分母，未提供或分母为零时保留待核。"""
    return [None if before in (0,None) or after is None else
            str((Decimal(after)*100/Decimal(before)).quantize(Decimal("0.01"),rounding=ROUND_HALF_UP))
            for before,after in zip(counts,counts[1:])]


def summarize(template, sessions, sources):
    stages = TEMPLATES[template][1]
    by_session = defaultdict(list)
    for source in sources:
        by_session[source.session_id].append(source)
    results = []
    for session in sessions:
        records = by_session[session.pk]
        counts = [None]*len(stages)
        if len(records)==1:
            values = {v.metric_definition.metric_code:v.integer_value for v in records[0].values.all()
                      if v.metric_definition.definition_version=="UV1"}
            counts = [values.get("mboss_uv_"+stage) for stage in stages]
        state = "MISSING" if not records else "CONFLICT" if len(records)>1 else "INCOMPLETE" if None in counts else "READY"
        results.append({"session_id":session.pk,"day":session.business_date.isoformat(),"state":state,
                        "sources":[s.pk for s in records],"counts":counts,"rates":conversions(counts)})
    # 任一场有未明的该层人数时该层合计待核，避免悄悄缩小某个分子的统计范围。
    totals = [sum(group) if None not in group else None for group in zip(*(row["counts"] for row in results))]
    if not results:
        totals = [None]*len(stages)
    return {"stages":[STAGES[stage][0] for stage in stages],"results":results,"counts":totals,"rates":conversions(totals)}
