"""管理层月人工由财务明确选择是否分摊、承担项目及金额或比例。"""
from decimal import Decimal

from django.core.exceptions import ValidationError

from apps.pm.allocation_models import LaborAllocationBatch
from .allocations import (MAX_DESTINATIONS, _source, confirm_labor_allocation_batch,
                          record_labor_allocation_batch)
from .operations import _required_text
from .projects import _number
from kit import money


def management_batches(cost):
    """同一人同月沿用同一条版本链，人员成本换版后仍可更正。"""
    return LaborAllocationBatch.objects.filter(batch_code=f'WB-MGMT-{cost.period_month:%Y%m}-{cost.employee_id}').order_by('-revision_no')


def management_destinations(participates, entries):
    """金额和百分比按原始十进制输入保留，项目重复或合计越界由分摊服务统一校验。"""
    if type(participates) is not bool or not isinstance(entries,list) or len(entries) > MAX_DESTINATIONS:
        raise ValidationError('请选择是否参与分摊及有效项目明细。')
    if participates != bool(entries):
        raise ValidationError('参与分摊时至少选一个项目，选择不参与时请清空项目。')
    destinations = []
    for entry in entries:
        if not isinstance(entry,dict) or type(entry.get('project_id')) is not int or not 0 < entry['project_id'] < 2**63:
            raise ValidationError('请选择有效的参与项目。')
        row = {'project_id':entry['project_id'], 'method_code':'MANUAL'}
        if set(entry) == {'project_id','amount'}:
            row['allocated_amount'] = format(_number(entry['amount'],'项目承担金额',18,2),'.2f')
        elif set(entry) == {'project_id','percent'}:
            percent = _number(entry['percent'],'分摊百分比',9,6)
            if percent > 100:
                raise ValidationError('分摊比例最多为 100%。')
            row['allocation_ratio'] = format(percent / Decimal(100),'f')
        else:
            raise ValidationError('每个项目只能填写金额或比例其中一项。')
        destinations.append(row)
    return sorted(destinations,key=lambda row:row['project_id'])


def management_review(cost, destinations, reason):
    """预览和保存共用成本与落分逻辑。有比例落分尾差时由余数最合适的比例行承担一分。"""
    note = _required_text(reason,'change_reason',1000)
    source = {'employee_month_cost_id':cost.pk,'personnel_group_code':'MANAGEMENT','basis_note':note,
              'destinations':destinations}
    _, totals, lines, _ = _source(source,cost.period_month,None)
    tail = totals['rounding_difference']
    if tail:
        direction = 1 if tail > 0 else -1
        ranked = sorted((direction*(values['unrounded_amount']-values['allocated_amount']),-fields['line_no'])
                        for fields,values in lines if fields.get('allocation_ratio') is not None
                        and (direction > 0 or values['allocated_amount'] >= Decimal('0.01')))
        source['rounding_cent_lines'] = sorted(-index for _,index in ranked[::-1][:int(abs(tail)*100)])
        _, totals, lines, _ = _source(source,cost.period_month,None)
    result = {k:money.fmt(totals[k]) for k in ('source_amount','allocated_amount','unallocated_amount')}
    result['projects'] = [{'id':fields['project_id'],'amount':money.fmt(values['allocated_amount']),
                           'rounding':money.fmt(values['rounding_adjustment'])}
                          for fields,values in lines if fields.get('project_id')]
    return source,result


def save_management_share(cost,source,prior_id,actor_id):
    """复用正式分摊批次的幂等、版本校验、成本凭据和项目月结归属。"""
    batch = record_labor_allocation_batch(batch_code=f'WB-MGMT-{cost.period_month:%Y%m}-{cost.employee_id}',
        period_month=cost.period_month, rule_version='WB-MANAGEMENT-V1',coverage_code='COMPANY',sources=[source],
        actor_id=actor_id,supersedes_id=prior_id,change_reason=source['basis_note'] if prior_id else None)
    return confirm_labor_allocation_batch(batch.pk,actor_id=actor_id)
