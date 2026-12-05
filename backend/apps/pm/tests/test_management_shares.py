"""普通经办人选择管理层分摊、保留余额及更正；历史按原项目来源授权。"""
from django.test import TestCase, override_settings

from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in
from apps.hr.employee_cost_models import EmployeeMonthCost
from apps.pm.allocation_models import LaborAllocationBatch
from apps.pm.models import Project
from apps.pm.tests.labor_basis_data import seed_labor_basis
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class ManagementShareTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        admin=User.objects.create_superuser('management_test', PASSWORD, must_change_password=False)
        catalog=get_catalog()
        synchronize_catalog(catalog,publish_workbench=True,enable_workbench=True)
        cls.credentials=seed_labor_basis(admin,catalog)
        cls.cost=EmployeeMonthCost.objects.get(employee__full_name='样例选部门经理')
        cls.a,cls.b,cls.outside=Project.objects.filter(project_code__startswith='LB-').order_by('pk')

    def login(self,user='management_writer'):
        sign_in(self.client,user,self.credentials['MBOSS_E2E_'+user.upper()+'_PASSWORD'])

    def post(self,op,data):
        return self.client.post(f'/api/pm/labor-shares/management-{op}/',data,content_type='application/json')

    def test_amount_percentage_balance_and_opt_out(self):
        self.login()
        data={'cost_id':self.cost.pk,'participates':True,'reason':'本月管理投入',
              'projects':[{'project_id':self.a.pk,'percent':'25'},{'project_id':self.b.pk,'amount':'220'}]}
        preview=self.post('review',data)
        self.assertEqual(preview.status_code,200,preview.content)
        result=preview.json()
        self.assertEqual((result['source_amount'],result['allocated_amount'],result['unallocated_amount']),('1200.00','520.00','680.00'))
        self.assertEqual([row['amount'] for row in result['projects']],['300.00','220.00'])
        first={**data,'prior_batch_id':None}
        for _ in range(2):
            saved=self.post('confirm',first)
            self.assertEqual(saved.status_code,204,saved.content)
        prior=LaborAllocationBatch.objects.get(rule_version='WB-MANAGEMENT-V1')
        skipped={**data,'participates':False,'reason':'本月公司承担','projects':[]}
        self.assertEqual(self.post('review',skipped).json()['unallocated_amount'],'1200.00')
        self.assertEqual(self.post('confirm',{**skipped,'prior_batch_id':None}).status_code,400)
        self.assertEqual(self.post('confirm',{**skipped,'prior_batch_id':prior.pk}).status_code,204)
        versions=self.post('history',{'cost_id':self.cost.pk}).json()['versions']
        self.assertEqual([row['participates'] for row in versions],[False,True])
        self.assertEqual([(row['allocated'],row['remaining']) for row in versions],[('0.00','1200.00'),('520.00','680.00')])
        self.assertEqual(versions[1]['projects'][0]['name'],self.a.name)

    def test_invalid_inputs_and_department_scope(self):
        self.login()
        form={'cost_id':self.cost.pk,'participates':True,'reason':'核对原单'}
        for projects in ([],[{'project_id':self.a.pk,'percent':'101'}],
                         [{'project_id':self.a.pk,'percent':'30'},{'project_id':self.b.pk,'amount':'900'}],
                         [{'project_id':self.a.pk,'percent':'30'},{'project_id':self.a.pk,'amount':'20'}]):
            with self.subTest(projects=projects):
                self.assertEqual(self.post('review',{**form,'projects':projects}).status_code,400)
        self.assertEqual(self.post('review',{**form,'projects':[{'project_id':self.outside.pk,'amount':'1'}]}).status_code,403)
        self.login('labor_writer')
        self.assertEqual(self.post('history',{'cost_id':self.cost.pk}).status_code,403)
