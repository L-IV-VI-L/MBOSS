"""管理层成本的历史、预览与确认。逐次校验员工成本归属及涉及的项目。"""
from django.core.exceptions import ValidationError
from rest_framework.response import Response

from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.hr.models import Employee
from apps.infra.api.pagination import validate_query
from apps.infra.services.authorization_audit import record_change, record_read
from apps.rbac.api.base import ResourceAPIView
from apps.rbac.api.business import positive_id, related
from apps.rbac.services.control import control_transaction
from apps.rbac.services.declarations import Ownership
from apps.rbac.services.policy import for_user
from kit import money
from .count_share_api import require_plain
from .labor_declaration import MANAGEMENT_WRITE
from .models import Project
from .services.management_shares import (management_batches, management_destinations, management_review,
                                        save_management_share)


RESOURCE = 'pm.labor_share'
ACTION = 'manage_share'


def authorize(policy,department_id):
    owner = Ownership(department_id=department_id)
    require_plain(policy,RESOURCE,owner,('project_id','allocated_amount','participates','allocation_percent','change_reason'))
    policy.require_write_fields(RESOURCE,ACTION,owner,MANAGEMENT_WRITE)


def cost_and_project_rights(policy,cost,project_ids):
    """财务操作者同时需要成本来源及各项目的明确办理权，零项目仍按人员部门鉴权。"""
    require_plain(policy,'hr.employee_cost',cost,('cost_amount','period_month','status_code'))
    authorize(policy,cost.department_id)
    labels = {}
    for pk in sorted(set(project_ids)):
        project = related(policy,'pm.project',Project.objects.select_for_update(),pk=pk)
        require_plain(policy,'pm.project',project,('name',))
        authorize(policy,project.department_id)
        labels[pk] = project.name
    return labels


class ManagementShare(ResourceAPIView):
    resource_code = RESOURCE
    action_map = {'post':ACTION}
    operation = 'review'

    def post(self,request):
        validate_query(request)
        data = request.data
        keys = {'cost_id'} if self.operation=='history' else {'cost_id','participates','projects','reason'}
        if self.operation == 'confirm':
            keys.add('prior_batch_id')
        if not isinstance(data,dict) or set(data)!=keys:
            raise ValidationError('请核对管理层分摊所需字段。')
        with control_transaction():
            policy = for_user(request.user)
            cost = related(policy,'hr.employee_cost',EmployeeMonthCost.objects.filter(status_code='CONFIRMED'),
                           pk=positive_id(data['cost_id']))
            batches = management_batches(cost)
            last = batches.first()
            if self.operation == 'history':
                cost_and_project_rights(policy,cost,[])
                versions = []
                for batch in batches:
                    source = batch.sources.select_related('employee_month_cost').get()
                    original_cost = related(policy,'hr.employee_cost',EmployeeMonthCost.objects.all(),pk=source.employee_month_cost_id)
                    labels = cost_and_project_rights(policy,original_cost,batch.coverage_snapshot['project_ids'])
                    amounts = source.read_amounts()
                    versions.append({'id':batch.pk,'revision':batch.revision_no,'cost_id':source.employee_month_cost_id,
                        'participates':bool(labels),'reason':source.classification_snapshot['basis_note'],
                        'at':batch.confirmed_at,'total':money.fmt(amounts['source_amount']),
                        'allocated':money.fmt(amounts['allocated_amount']),'remaining':money.fmt(amounts['unallocated_amount']),
                        'projects':[{'id':line.project_id,'name':labels[line.project_id],
                                     'amount':money.fmt(line.allocated_amount),
                                     'percent':format(line.allocation_ratio*100,'f') if line.allocation_ratio is not None else None}
                                    for line in source.allocations.exclude(project=None).order_by('line_no')]})
                record_read(actor=request.user,resource=RESOURCE,action=ACTION,target=cost.pk)
                return Response({'versions':versions},headers={'Cache-Control':'private, no-store'})
            destinations = management_destinations(data['participates'],data['projects'])
            affected = set(last.coverage_snapshot['project_ids']) if last else set()
            labels = cost_and_project_rights(policy,cost,affected.union(row['project_id'] for row in destinations))
            Employee.objects.select_for_update().get(pk=cost.employee_id)
            source, report = management_review(cost,destinations,data['reason'])
            if self.operation == 'review':
                for row in report['projects']:
                    row['name'] = labels[row['id']]
                record_read(actor=request.user,resource=RESOURCE,action=ACTION,target=cost.pk)
                return Response({**report,'prior_batch_id':last.pk if last else None},headers={'Cache-Control':'private, no-store'})
            prior = data['prior_batch_id']
            batch = save_management_share(cost,source,None if prior is None else positive_id(prior),request.user.pk)
            if not last or last.pk!=batch.pk:
                record_change(actor=request.user,resource=RESOURCE+'.action.'+ACTION,action='policy.write',target=batch)
            return Response(status=204)
