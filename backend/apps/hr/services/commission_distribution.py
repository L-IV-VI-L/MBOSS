"""用项目经理确认的名单、实播和结款分配提成；计算沿用正式方案及其原始金额精度。"""

from decimal import Decimal
from django.core.exceptions import ValidationError
from apps.pm.models import SettlementFeedback
from apps.pm.services import role_month_basis
from kit import money
from .commission_formula import equal_share_amount, trial_shares


def kinds(rule, mode):
    codes = {item["code"] for item in rule.plan_version.input_schema}
    rank = "rank" in codes or rule.configuration["distribution"].get("rank") is not None
    required = []
    if rank:
        required.append("RANK")
    elif mode == "WEIGHTED":
        required.append("HOURS")
    if "personal_settlement" in codes:
        required.append("SETTLEMENT")
    return required


def originals(rule, mode, month, settlement_id):
    selected = []
    for kind in kinds(rule, mode):
        key = ""
        if kind == "SETTLEMENT":
            source = SettlementFeedback.objects.filter(pk=settlement_id, project_id=rule.project_id).first()
            if not source:
                raise ValidationError("请选择个人结款所采用的财务原单。")
            key = source.feedback_key
        basis = role_month_basis.current(rule.project_id, month, rule.role_code, kind, key)
        if not basis or (kind == "SETTLEMENT" and basis.settlement_id != settlement_id):
            raise ValidationError("请先在项目档案确认该角色当月的业绩归属及财务原单版本。")
        role_month_basis.verify(basis)
        selected.append(basis)
    return selected


def person(basis, employee):
    row = next((r for r in basis.facts["rows"] if r["employee"] == employee), None)
    if not row or row["issue"] or not row["job"]:
        raise ValidationError("员工当月的归属或任用待核。")
    return row


def dates(bases, member, month, end, *, duty_only=False):
    """月份是结算归属，成员和任用按实际参与时段核验。"""
    from datetime import date

    if not bases:
        # 月中加入的替播按有效成员窗口查任用，金额仍按本品牌业务月内的已核准时段。
        if duty_only:
            return max(month, member.valid_from), min(end, member.valid_to or end)
        return month, end
    row = person(bases[0], member.employee_id)
    for pk, start, stop in row["windows"]:
        if pk == member.pk:
            return date.fromisoformat(start), date.fromisoformat(stop)
    raise ValidationError("本任用与所选成员的有效期间不交叠。")


def rankings(basis):
    scores = {r["employee"]: Decimal(r["gsv"]) for r in basis.facts["rows"]}
    ranks = {}
    groups = {}
    for employee, score in scores.items():
        groups.setdefault(score, []).append(employee)
    position = 1
    for score, peers in sorted(groups.items(), reverse=True):
        for index, employee in enumerate(sorted(peers)):
            ranks[employee] = (position, len(peers), index)
        position += len(peers)
    return ranks


def inputs(bases, employee, definitions):
    adopted, manifests = {}, {}
    for basis in bases:
        row = person(basis, employee)
        values = {}
        if basis.kind == "RANK":
            values = {"rank": rankings(basis)[employee][0], "personal_gsv": row["gsv"]}
        elif basis.kind == "SETTLEMENT":
            values = {"personal_settlement": row.get("amount")}
        for code in values.keys() & definitions.keys():
            if values[code] is None:
                raise ValidationError("本人结款金额尚待项目经理明确归属。")
            adopted[code] = Decimal(values[code])
            manifests[code] = {
                "unit_code": definitions[code][1],
                "source_kind": "PM_ROLE_MONTH",
                "source_version_ids": [basis.pk],
                "employee_id": employee,
            }
    return adopted, manifests


def pool_weights(basis, mode, selected_rank):
    ranks = rankings(basis) if selected_rank is not None else {}
    eligible = {}
    for row in basis.facts["rows"]:
        person_id = row["employee"]
        if selected_rank is not None:
            start, count, _ = ranks[person_id]
            if not start <= selected_rank < start + count:
                continue
        eligible[person_id] = (None, Decimal(row["seconds"] if mode == "WEIGHTED" else 1))
    if not any(weight for _, weight in eligible.values()):
        raise ValidationError("共享池缺少已核准的正实播时长或领取人。")
    return eligible


def check_tied_awards(rule, bases, rows):
    """同名次的每个奖档需要有一个可确定的奖额，不能因另一个未对齐的个人指标超发。"""
    from .performance import trial_plan_version

    ranked = next((basis for basis in bases if basis.kind == "RANK"), None)
    if not ranked or rule.configuration["distribution"]["mode"] != "INDEPENDENT":
        return
    ranks = rankings(ranked)
    selected = rule.configuration["distribution"].get("rank")
    awards = {}
    for _, member, total, evidence in rows:
        start, count, _ = ranks[member.employee_id]
        if count == 1:
            continue
        values = evidence["inputs"]
        for position in range(start, start + count):
            if selected is not None and selected != position:
                continue
            amount = (
                trial_plan_version(version_id=rule.plan_version_id, inputs={**values, "rank": str(position)})
                if "rank" in values
                else total
            )
            if awards.setdefault(position, amount) != amount:
                raise ValidationError("并列人员在同一奖档的计奖金额不一致，请先核对个人来源或明确档位奖金。")


def payment(rule, mode, bases, employee, total, values, members, ordinal):
    """正式金额与确认预览使用同一个分配函数。并列占用的档位金额合计后按分均摊。"""
    from .performance import trial_plan_version

    by_kind = {b.kind: b for b in bases}
    ranked = by_kind.get("RANK")
    selected_rank = rule.configuration["distribution"].get("rank")
    if ranked:
        ranks = rankings(ranked)
        start, count, index = ranks[employee]
        positions = range(start, start + count)
        if selected_rank is not None and selected_rank not in positions:
            return money.round_money(0)
        if mode == "INDEPENDENT":
            prize = money.ZERO
            for position in positions:
                if selected_rank is not None and position != selected_rank:
                    continue
                prize += (
                    trial_plan_version(version_id=rule.plan_version_id, inputs={**values, "rank": str(position)})
                    if "rank" in values
                    else total
                )
            return equal_share_amount(prize, count, index)
    if mode == "INDEPENDENT":
        return money.round_money(total)
    if mode == "EQUAL" and not ranked:
        return equal_share_amount(total, members, ordinal)
    basis = ranked or by_kind["HOURS"]
    eligible = pool_weights(basis, mode, selected_rank)
    result = trial_shares(total, {"mode": mode}, eligible)
    return next(Decimal(r["amount"]) for r in result["shares"] if r["id"] == employee)
