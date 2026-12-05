"""一张租金原单按当月全部房号均摊，房号及承担项目随财务原单冻结。"""
from collections import defaultdict
from decimal import Decimal
import unicodedata

from django.core.exceptions import ValidationError

from apps.pm.models import Project
from apps.pm.services.close_review import month_versions
from apps.pm.services.expense_allocation import MAX_SHARES, expense_allocation_projects
from apps.rbac.api.business import positive_id
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import PolicyDenied
from kit import money


def inputs(snapshot):
    """重新核对或更正仅沿用当时由财务填写的字段，所有金额和项目归属再次由系统计算。"""
    return [{key:room[key] for key in ('number','use','project_id') if key in room} for room in snapshot]


def require_projects(policy,projects,departments):
    """财务原单涉及多个项目时同时核对现属部门与采用版本当时的部门。"""
    for owner in [*projects, *(Ownership(department_id=pk) for pk in set(departments))]:
        if policy.read_fields('pm.project','view',owner).get('name') != 'PLAIN':
            raise PolicyDenied('field')


def readable(policy,snapshot):
    ids = {room['project_id'] for room in snapshot if room['use']=='PROJECT'}
    try:
        projects = list(policy.scope('pm.project','view').filter(Project.objects.filter(pk__in=ids))) if ids else []
        if len(projects)!=len(ids):
            return False
        require_projects(policy,projects,(room['department_id'] for room in snapshot if room['use']=='PROJECT'))
    except PolicyDenied:
        return False
    return True


def prepare(policy,month,total,rooms):
    """按整数分分配，余下的分按原单房号登记顺序逐间给出。退款使用相同顺序反向分配。"""
    if not isinstance(rooms,list) or not rooms:
        raise ValidationError('请至少登记一个实际房号，含空置房间。')
    result, seen, projects = [], set(), set()
    unit, spare = divmod(int(abs(total)*100),len(rooms))
    sign = -1 if total < 0 else 1
    for index,entry in enumerate(rooms):
        if not isinstance(entry,dict) or entry.get('use') not in ('PROJECT','VACANT','PENDING'):
            raise ValidationError('每个房号须选择承担项目、空置或项目待确认。')
        use = entry['use']
        expected = {'number','use','project_id'} if use=='PROJECT' else {'number','use'}
        if set(entry)!=expected or not isinstance(entry['number'],str):
            raise ValidationError('请核对房号与项目字段。')
        number = unicodedata.normalize('NFKC',entry['number']).strip()
        if not number or len(number)>64 or any(unicodedata.category(ch).startswith('C') for ch in number):
            raise ValidationError('房号应为 1 至 64 个可见字符。')
        if number.casefold() in seen:
            raise ValidationError(f'房号 {number} 重复，请每间只登记一次。')
        seen.add(number.casefold())
        cents = sign*(unit+(1 if index<spare else 0))
        row = {'number':number,'use':use,'amount':money.fmt(Decimal(cents).scaleb(-2))}
        if use=='PROJECT':
            row['project_id'] = positive_id(entry['project_id'])
            projects.add(row['project_id'])
        result.append(row)
    if projects:
        if len(projects)>MAX_SHARES:
            raise ValidationError(f'每笔共享费用最多归入 {MAX_SHARES} 个项目。')
        visible = policy.scope('pm.project','view').filter(Project.objects.filter(pk__in=projects)).in_bulk()
        if visible.keys()!=projects:
            raise PolicyDenied()
        versions = {v.project_id:v for v in month_versions(month).filter(project_id__in=expense_allocation_projects(month).filter(pk__in=projects))}
        if versions.keys()!=projects:
            raise ValidationError('所选项目在费用月份须有有效的项目档案。')
        require_projects(policy,visible.values(),(v.department_id for v in versions.values()))
        for room in result:
            if room['use']=='PROJECT':
                version = versions[room['project_id']]
                room.update(project_version_id=version.pk,department_id=version.department_id,project_name=version.project_name_snapshot)
    return result


def project_shares(snapshot):
    """多房同项目合并一笔，未选项目及落分为零的房号保留在财务原单。"""
    shares = defaultdict(lambda:money.ZERO)
    for room in snapshot:
        if room['use']=='PROJECT':
            shares[room['project_id']] += money.d(room['amount'])
    return [{'project_id':pk,'amount':money.fmt(value)} for pk,value in sorted(shares.items()) if value]
