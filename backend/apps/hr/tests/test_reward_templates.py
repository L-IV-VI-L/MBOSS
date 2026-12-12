"""项目净结款的两条来源、部门专项配置、版本授权以及工资副作用回归。"""
from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase, override_settings
from apps.core.models import User
from apps.core.tests.test_authentication import FAST_HASHERS, PASSWORD, sign_in, submit
from apps.core.tests.workbench_role_fixtures import create_operator
from apps.finance.services.income import record_income
from apps.hr.models import PerformanceItem, PayrollRecord, ProjectCommissionRule, SpecialRewardTemplate
from apps.hr.services.cooperation_templates import cooperation_templates
from apps.hr.services.custom_commission_month import review_month
from apps.hr.services.custom_commission_rules import publish_rule, save_draft, trial_configuration
from apps.hr.services.performance_results import get_performance_item_amounts
from apps.hr.services.special_reward_templates import catalog, trial
from apps.hr.tests.reward_template_data import reward_sources
from apps.pm.models import ProjectMember, SettlementFeedback
from apps.pm.services.finance_inputs import confirm_settlement_feedback
from apps.rbac.services.catalog import synchronize_catalog
from apps.rbac.services.registry import get_catalog


MONTH = date(2023, 5, 1)
API = "/api/hr/special-reward-templates/"


def defaults(fields):
    return {field["key"]:field["default"] for field in fields}


class TemplateFormulaTests(SimpleTestCase):
    def test_cooperation_rates_bases_and_ranked_templates(self):
        expected = {"whole-gsv":"2500.00", "participation-hours":"200.00", "team-equal":"2500.00", "team-hours":"2500.00",
                    "tiered-gsv":"1300.00", "roi-band":"1000.00", "gsv-threshold":"2500.00", "host-and-substitute":"150.00", "substitute-hours":"150.00","salary-manager":"2400.00","salary-operator":"1440.00",
                    "service-gsv":"8000.00", "settlement":"3200.00", "settlement-spend":"2240.00",
                    "financial-net":"2720.00", "net-after-spend":"2800.00", "personal-gsv":"2500.00",
                    "ranked-gsv":"2500.00", "personal-share":"800.00", "fixed-content":"1000.00"}
        for preset in cooperation_templates():
            with self.subTest(preset=preset["code"]):
                result = trial_configuration(preset["configuration"], preset["sample_inputs"], [{"id":1,"rank":1,"weight":"1"}])
                self.assertEqual(result["amount"], expected.pop(preset["code"]))
        self.assertFalse(expected)

    def test_special_amount_ranges_stages_and_pool_remainder(self):
        specs=catalog()
        def calculate(kind, terms=None, sample=None):
            spec=specs[kind]
            return trial(kind,defaults(spec["terms"]) | (terms or {}), defaults(spec["samples"]) | (sample or {}))
        expected = {"RECRUITMENT_MILESTONE":"200.00","RECRUITMENT_OPTIMIZATION":"500.00","FINANCE_REWARD":"800.00",
                    "DESIGN_FIXED":"1200.00","PRIVATE_DOMAIN":"1000.00","TALENT":"1000.00","MANUAL":"200.00"}
        self.assertEqual({k:calculate(k)["amount"] for k in specs},expected)
        self.assertEqual(calculate("RECRUITMENT_MILESTONE",{"payout":"cumulative"})["amount"],"100.00")
        self.assertEqual(calculate("PRIVATE_DOMAIN",{"method":"rate","rate":"3.5"})["amount"],"3500.00")
        self.assertEqual(trial("PRIVATE_DOMAIN",{"method":"fixed","fixed":"80"},{})["amount"],"80.00")
        self.assertEqual(calculate("MANUAL",{"direction":"deduct"})["amount"],"-200.00")
        result=calculate("FINANCE_REWARD",{"manager":"85"},{"received":"1","expense":"0"})
        self.assertEqual([row["amount"] for row in result["shares"]],["0.09","0.01"])
        for kind,term,sample in (("DESIGN_FIXED",{},{"amount":"999.99"}),("FINANCE_REWARD",{"pool":"101"},{}),
                ("FINANCE_REWARD",{},{"expense":"11000"}),("RECRUITMENT_OPTIMIZATION",{},{"compensation":"0.01"}),
                ("RECRUITMENT_MILESTONE",{"payout":"cumulative"},{"paid":"300"})):
            with self.subTest(kind=kind), self.assertRaises(ValidationError):
                calculate(kind,term,sample)


@override_settings(PASSWORD_HASHERS=FAST_HASHERS)
class RewardTemplateApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = User.objects.create_superuser("reward-admin", PASSWORD, must_change_password=False)
        synchronize_catalog(get_catalog(), publish_workbench=True, enable_workbench=True)
        cls.department,cls.env = reward_sources("QA-REWARD", MONTH, None, None)

    def user(self, name, rights, fields=None):
        user=create_operator(admin=self.admin,catalog=get_catalog(),username=name,password=PASSWORD,department=self.department,
            department_ids=(self.department.pk,),rights=rights,menus=(),read_fields=fields)
        sign_in(self.client,user.username)
        return user

    def test_archive_latest_series_preserves_versions_and_blocks_replay(self):
        self.user("reward-author", {"hr.commission_scheme": "view create"})
        body = {"kind": "MANUAL", "terms": defaults(catalog()["MANUAL"]["terms"]), "name": "专项",
                "previous_id": None, "request_key": str(uuid4())}
        first = submit(self.client, API, body).json()
        second = submit(self.client, API, body | {"previous_id": first["id"], "request_key": str(uuid4())}).json()
        endpoint = API + str(second["id"]) + "/archive/"
        self.assertTrue(self.client.get(API).json()["results"][0]["can_archive"])
        self.assertEqual(submit(self.client, API+str(first["id"])+"/archive/", {"revision": 1}).status_code, 400)
        self.assertEqual(submit(self.client, endpoint, {"revision": 1}).status_code, 400)
        self.assertEqual(submit(self.client, endpoint, {"revision": 2}).status_code, 204)
        self.assertEqual(self.client.get(API).json()["results"], [])
        self.assertEqual(self.client.get(API, {"series": first["series"]}).json()["results"], [])
        self.assertEqual(SpecialRewardTemplate.objects.filter(archived_at__isnull=False).count(), 2)
        self.assertEqual(submit(self.client, API, body).status_code, 400)
        self.assertEqual(submit(self.client, API, body | {"previous_id": second["id"], "request_key": str(uuid4())}).status_code, 400)

    def test_special_version_history_replay_and_field_access(self):
        self.user("reward-hr",{"hr.commission_scheme":"view create"})
        terms=defaults(catalog()["FINANCE_REWARD"]["terms"])
        body={"kind":"FINANCE_REWARD","terms":terms,"request_key":str(uuid4()),"previous_id":None,"name":"财务奖励"}
        response=submit(self.client,API,body)
        self.assertEqual(response.status_code,200,response.content)
        first=response.json()
        self.assertEqual(submit(self.client,API,body).json()["id"],first["id"])
        second=body | {"previous_id":first["id"],"terms":terms|{"manager":"80"},"request_key":str(uuid4())}
        self.assertEqual(submit(self.client,API,second).json()["revision"],2)
        self.assertEqual(submit(self.client,API,second|{"request_key":str(uuid4())}).status_code,400)
        response=self.client.get(API,{"series":first["series"]})
        self.assertEqual(response.status_code,200,response.content)
        versions=response.json()["results"]
        self.assertEqual([(r["revision"],r["current"],r["terms"]["manager"]) for r in versions],[(2,True,"80"),(1,False,"85")])
        self.assertEqual(len(self.client.get(API).json()["results"]),1)
        self.user("reward-reader",{"hr.commission_scheme":"view"})
        self.assertFalse(self.client.get(API).json()["can_edit"])
        self.assertEqual(submit(self.client,API,second).status_code,403)
        self.user("reward-mask",{"hr.commission_scheme":"view"},{"hr.commission_scheme":("id","plan_name","basis")})
        self.assertEqual(self.client.get(API).status_code,403)
        self.assertEqual(submit(self.client,API+"trial/",{"kind":"FINANCE_REWARD","terms":terms,"samples":{}}).status_code,403)
        self.assertFalse(PerformanceItem.objects.exists() or PayrollRecord.objects.exists())
        self.assertEqual(SpecialRewardTemplate.objects.count(),2)

    def test_two_projects_choose_and_freeze_different_net_sources(self):
        presets={t["code"]:t for t in cooperation_templates()}
        for i,code,expected in ((1,"financial-net","2720.00"),(2,"net-after-spend","2800.00")):
            project_id=int(self.env[f"MBOSS_E2E_REWARD_PROJECT_{i}"])
            member=ProjectMember.objects.get(project_id=project_id)
            receipt=SettlementFeedback.objects.get(pk=self.env[f"MBOSS_E2E_REWARD_RECEIPT_{i}"])
            spec=presets[code]
            draft=save_draft(project_id=project_id,actor_id=None,data={"role_code":member.role_code,"effective_month":"2023-05",
                "name":spec["name"],"configuration":spec["configuration"],"sample_inputs":spec["sample_inputs"]})
            publish_rule(project_id=project_id,rule_id=draft.pk,revision=1,actor_id=None)
            options={"settlement_id":receipt.pk,"note":"本项目整月凭据"}
            preview=review_month(member,MONTH,**options)
            self.assertEqual(preview["amount"],expected)
            item=review_month(member,MONTH,version=preview["version"],**options)
            self.assertEqual(get_performance_item_amounts(item).net_amount,Decimal(expected))
            frozen=item.performance_input
            line=frozen.sources.get(source_kind_code="PROJECT_SETTLEMENT")
            self.assertEqual(line.settlement_feedback_id,receipt.pk)
            self.assertEqual(line.metric_code,"project_net_settlement" if i==1 else "project_settlement")
            if i==1:
                self.assertEqual(frozen.extra_source_manifest[line.metric_code]["source_field"],"net_settlement_amount")
                self.check_finance_revision(member,receipt,item)
        self.assertEqual(ProjectCommissionRule.objects.count(),2)
        self.assertFalse(PayrollRecord.objects.exists())

    def check_finance_revision(self,member,previous,original):
        inputs={"recognized_income_amount":"100000","business_period_month":MONTH.isoformat(),
                "settlement_period_month":MONTH.isoformat(),"settled_at":previous.occurred_at.isoformat(),
                "source_reference":"更正净结款来源","correction_reason":"模拟财务核对"}
        def amend(prior,fields):
            draft=record_income(member.project_id,prior.financial_record_key,inputs|fields,actor_id=None,prior=prior)
            return confirm_settlement_feedback(draft.pk)
        copy=amend(previous,{})
        self.assertEqual(copy.net_settlement_amount,Decimal("68000"))
        missing=amend(copy,{"net_settlement_amount":None})
        with self.assertRaises(ValidationError):
            review_month(member,MONTH,missing.pk,"整月业务")
        with self.assertRaises(ValidationError):
            review_month(member,MONTH,previous.pk,"旧版")
        zero=amend(missing,{"net_settlement_amount":"0"})
        self.assertEqual(review_month(member,MONTH,zero.pk,"核准零净额")["amount"],"0.00")
        self.assertEqual(get_performance_item_amounts(original).net_amount,Decimal("2720.00"))
        rights={"hr.commission_scheme":"view","hr.scheme_choice":"view","hr.project_plan":"view review_month",
                "pm.project":"view","pm.member":"view","pm.project_room":"view","finance.income":"view"}
        for i,(field,status) in enumerate((("settlement_amount",403),("net_settlement_amount",200))):
            self.user("reward-net-"+str(i),rights,{"finance.income":("id","business_period_month","project_id","status_code",field)})
            res=submit(self.client,"/api/hr/custom-commission/month-review/",{"member_id":member.pk,
                "settlement_feedback_id":zero.pk,"coverage_note":"整月原单","period_month":"2023-05"})
            self.assertEqual(res.status_code,status,res.content)
