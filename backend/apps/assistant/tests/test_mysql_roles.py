"""在随机 MySQL 测试库使用正式 Session、目录、授权和审计。"""
from unittest.mock import patch
from django.test import Client, TestCase, override_settings
from django.db import connection
from apps.core.models import User
from apps.core.tests.test_authentication import PASSWORD, sign_in
from apps.rbac.services.authorization import FieldRule, GrantRule, assign_role, create_role, replace_authorizations
from apps.rbac.services.catalog import set_module_enabled, synchronize_catalog
from apps.rbac.services.registry import get_catalog
from ..models import Feedback, Turn

CONV = "assistant.conversation"
FB = "assistant.feedback"
FIN = "finance.receipt"
BASE = "/api/assistant/"


def seed(password):
    cat = get_catalog()
    admin = User.objects.create_superuser("assistant_qa_admin",password,must_change_password=False)
    synchronize_catalog(cat,publish_workbench=True,enable_workbench=True)
    set_module_enabled("assistant",True,actor=admin,catalog=cat)
    profiles={}
    for name in ("assistant_qa_operator","assistant_qa_reviewer","assistant_qa_menu_only"):
        user=User.objects.create_user(name,password,must_change_password=False)
        role=create_role(actor=admin,catalog=cat,code=name,name=name)
        menus=[CONV+".menu.use"]
        grants=[]
        if name!="assistant_qa_menu_only":
            grants.extend([
                GrantRule(CONV+".action.view","SELF",(),tuple(FieldRule(CONV+".field."+f,"PLAIN") for f in ("title","question","answer","citations"))),
                GrantRule(CONV+".action.ask","SELF",(),(FieldRule(CONV+".field.question",can_write=True),)),
                GrantRule(FB+".action.view","SELF",(),tuple(FieldRule(FB+".field."+f,"PLAIN") for f in ("description","category","status"))),
                GrantRule(FB+".action.create","SELF",(),tuple(FieldRule(FB+".field."+f,can_write=True) for f in ("description","category"))),
            ])
        if name=="assistant_qa_operator":
            grants.extend(GrantRule(CONV+".action."+action, "SELF", (), ()) for action in ("manual_ai", "general_chat", "forget"))
            menus.append(FIN+".menu.list")
            grants.append(GrantRule(FIN+".action.view","ALL",(),()))
        if name=="assistant_qa_reviewer":
            grants.extend([
                GrantRule(FB+".action.review","ALL",(),tuple(FieldRule(FB+".field."+f,"PLAIN") for f in ("description","category","status"))),
                GrantRule(FB+".action.resolve","ALL",(),(FieldRule(FB+".field.status",can_write=True),)),
            ])
        replace_authorizations(actor=admin,catalog=cat,role_id=role.pk,grants=tuple(grants),menus=tuple(menus))
        assign_role(actor=admin,catalog=cat,role_id=role.pk,user_id=user.pk)
        profiles[name]=(user,role,grants,menus)
    return admin,cat,profiles


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class AssistantRolesTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin, _, cls.profiles=seed(PASSWORD)

    def clients(self):
        result={}
        for name,(user,_,_,_) in self.profiles.items():
            client=Client()
            self.assertEqual(sign_in(client,user.username,PASSWORD).status_code,200)
            result[name.partition("assistant_qa_")[2]]=client
        return result

    def post(self, c, path, data, key):
        return c.post(BASE+path,data,content_type="application/json",HTTP_IDEMPOTENCY_KEY=key)

    def test_module_menus_actions_and_data_scope(self):
        self.assertIn(connection.vendor,["mysql"])
        c=self.clients()
        self.assertEqual(c["menu_only"].get(BASE).status_code,403)
        self.assertEqual(c["operator"].get(BASE).status_code,200)
        self.assertFalse(c["operator"].get(BASE).json()["can_review"])
        self.assertTrue(c["reviewer"].get(BASE).json()["can_review"])
        self.assertEqual(c["operator"].get(BASE+"queue/").status_code,403)
        self.assertNotEqual(Client().get(BASE).status_code,200)
        self.assertIn("cash-receipt",{x["id"] for x in c["operator"].get(BASE+"manual/").json()["results"]})
        self.assertNotIn("cash-receipt",{x["id"] for x in c["reviewer"].get(BASE+"manual/").json()["results"]})

    def test_workbench_admin_gets_own_assistant_but_not_feedback_queue(self):
        client = Client()
        self.assertEqual(sign_in(client, self.admin.username, PASSWORD).status_code, 200)
        self.assertEqual(client.get(BASE).status_code, 200)
        self.assertEqual(client.get(BASE+"queue/").status_code, 403)

    def test_ask_replay_and_revoke_citation(self):
        c=self.clients()
        q={"question":"回款原单"}
        first=self.post(c["operator"],"ask/",q,"qa-ask-test-001")
        self.assertEqual(first.status_code,200,first.content)
        self.assertEqual(first.json()["citations"][0]["id"],"cash-receipt")
        self.assertEqual(first.json(),self.post(c["operator"],"ask/",q,"qa-ask-test-001").json())
        self.assertEqual(Turn.objects.count(),1)
        target=BASE+f'threads/{first.json()["thread_id"]}/'
        self.assertEqual(c["reviewer"].get(target).status_code,403)
        self.assertEqual(c["operator"].get(target).json()["messages"][1]["citations"][0]["id"],"cash-receipt")
        _,role,grants,menus=self.profiles["assistant_qa_operator"]
        replace_authorizations(actor=self.admin,catalog=get_catalog(),role_id=role.pk,grants=tuple(x for x in grants if not x.action.startswith(FIN+".")),menus=tuple(menus))
        history=c["operator"].get(target).json()["messages"][1]
        self.assertEqual(history["citations"],[])
        self.assertIn("重新提问",history["text"])

    def test_general_chat_privacy_replay_and_offline(self):
        client = self.clients()["operator"]
        with patch("apps.assistant.services.provider.general_answer", return_value="推荐《海底两万里》。") as model:
            hello = self.post(client,"ask/",{"question":"你好！"},"chat-hello-001").json()
            self.assertEqual(hello["mode"],"chat")
            self.assertEqual(self.post(client,"ask/",{"question":"查员工工资","channel":"general"},"chat-blocked-001").status_code,400)
            model.assert_not_called()
            body = {"question":"推荐一本科幻小说","channel":"general","thread_id":hello["thread_id"]}
            result = self.post(client,"ask/",body,"chat-general-001").json()
            self.assertEqual((result["mode"],result["citations"]),("general",[]))
            self.assertEqual(self.post(client,"ask/",body,"chat-general-001").json(),result)
            model.assert_called_once_with("推荐一本科幻小说")
            data = client.get(BASE+f'threads/{hello["thread_id"]}/').json()
            self.assertEqual(data["messages"][-1]["mode"],"general")
        with patch("apps.assistant.services.provider.general_answer", return_value=""):
            self.assertEqual(self.post(client,"ask/",{"question":"写个笑话","channel":"general"},"chat-offline-001").status_code,503)
            self.assertFalse(Turn.objects.filter(request_key="chat-offline-001").exists())

    def test_retention_and_personal_deletion_are_scoped(self):
        from datetime import timedelta
        from io import StringIO
        from django.core.management import call_command
        from django.utils import timezone
        from ..models import Thread
        c = self.clients()
        def make(client, key):
            return self.post(client, "ask/", {"question": "你好"}, key).json()["thread_id"]
        mine = make(c["operator"], "own-thread-1234")
        other = make(c["reviewer"], "old-thread-1234")
        self.assertEqual(c["operator"].delete(BASE + f"threads/{other}/").status_code, 403)
        self.assertEqual(c["reviewer"].delete(BASE + f"threads/{other}/").status_code, 403)
        Thread.objects.filter(pk=other).update(updated_at=timezone.now()-timedelta(days=40))
        for apply in (False, True):
            out = StringIO()
            call_command("purge_assistant_history", days=30, apply=apply, stdout=out)
            self.assertIn("1 个", out.getvalue())
            self.assertEqual(Thread.objects.filter(pk=other).exists(), not apply)
            self.assertTrue(Thread.objects.filter(pk=mine).exists())
        self.assertEqual(c["operator"].delete(BASE + f"threads/{mine}/").status_code, 204)
        self.assertFalse(Turn.objects.filter(thread_id=mine).exists())

    def test_selected_task_survives_reload_and_permissions_control_external_modes(self):
        admin = Client()
        self.assertEqual(sign_in(admin,self.admin.username,PASSWORD).status_code, 200)
        result = self.post(admin, "ask/", {"question":"2026年10月，客户回执在哪里登记？"}, "receipts-multi-01").json()
        self.assertEqual({r["id"] for r in result["citations"]}, {"invoice-application-delivery", "project-report-receipt"})
        self.assertIn("2026-10",result["answer"])
        thread = result["thread_id"]
        self.assertIn("客户月报回执",admin.get(BASE + f"threads/{thread}/").json()["messages"][-1]["text"])
        for question, expected, key in (
            ("我是说发票的，不是月报","invoice-application-delivery","receipts-multi-02"),
            ("客户一笔款付两个品牌","bank-receipt-claim","receipts-multi-03"),
            ("客户说周五给，钱还没到，我要不要点核销？","collection-followup","receipts-multi-04"),
            ("那我周四再问一次呢","collection-followup","receipts-multi-05"),
        ):
            answer = self.post(admin,"ask/",{"question":question,"thread_id":thread},key).json()
            self.assertEqual([r["id"] for r in answer["citations"]], [expected], answer)
        self.assertIn("下次跟进日", answer["answer"])
        with patch("apps.assistant.services.provider.general_answer") as model:
            denied = self.post(admin,"ask/",{"question":"讲个笑话","channel":"general"},"general-denied-01")
            self.assertEqual(denied.status_code,403)
            model.assert_not_called()

    def test_manual_ai_only_sends_authorized_excerpt_and_never_history(self):
        clients = self.clients()
        c = clients["operator"]
        first = self.post(c,"ask/",{"question":"回款原单"},"rag-first-local-01").json()
        with patch("apps.assistant.services.rag.enabled",return_value=True), patch("apps.assistant.services.provider.manual_answer") as model:
            def reply(question, passages):
                self.assertIn(question, ["那没核销算吗？", "钱到了，还没核销，算回款吗"])
                self.assertEqual(len(passages),1)
                self.assertEqual(set(passages[0]),{"编号","标题","摘录"})
                self.assertNotIn("/finance/",passages[0]["摘录"])
                self.assertIn("实际到账",passages[0]["标题"])
                quote = passages[0]["摘录"].splitlines()[0][:30]
                return {"answer":"先看回款记录的到账日期；到账和核销不是一回事。","evidence":[{"id":"1","quote":quote}]}
            model.side_effect = reply
            body = {"question":"那没核销算吗？","thread_id":first["thread_id"],"manual_ai":True}
            result = self.post(c,"ask/",body,"rag-follow-up-001").json()
            self.assertEqual(result["mode"],"rag")
            self.assertEqual(result["citations"][0]["id"],"cash-receipt")
            self.assertEqual(self.post(c,"ask/",body,"rag-follow-up-001").json(),result)
            model.assert_called_once()
            hidden = self.post(clients["reviewer"],"ask/",{"question":"回款原单","manual_ai":True},"rag-limited-001")
            self.assertEqual(hidden.status_code,403)
            restricted = self.post(c,"ask/",{"question":"回款5000元怎么记","manual_ai":True},"rag-amount-001").json()
            self.assertNotEqual(restricted["mode"],"rag")
            model.assert_called_once()

    def test_manual_ai_rejects_invented_evidence(self):
        c=self.clients()["operator"]
        with patch("apps.assistant.services.rag.enabled",return_value=True), patch("apps.assistant.services.provider.manual_answer",
                return_value={"answer":"生成该退款","evidence":[{"id":"1","quote":"捏造的业务流程引用"}]}):
            result=self.post(c,"ask/",{"question":"回款原单","manual_ai":True},"rag-bad-quote-001").json()
        self.assertEqual(result["mode"],"manual")
        self.assertNotIn("生成该退款",result["answer"])

    def test_feedback_review_does_not_forward_chat(self):
        c=self.clients()
        generated=self.post(c["operator"],"ask/",{"question":"回款原单"},"qa-ask-test-002").json()
        desc={"description":"请更新步骤示例","category":"missing","thread_id":generated["thread_id"]}
        first=self.post(c["operator"],"feedback/",desc,"qa-feedback-01")
        self.assertEqual(first.status_code,201,first.content)
        self.assertEqual(first.json(),self.post(c["operator"],"feedback/",desc,"qa-feedback-01").json())
        fid=first.json()["id"]
        got=c["reviewer"].get(BASE+"queue/").json()["results"]
        self.assertEqual(got,[{"id":fid,"description":"请更新步骤示例","category":"missing","status":"new"}])
        self.assertEqual(c["reviewer"].get(BASE+"feedback/").json()["results"],[])
        for status in ["handling","resolved"]:
            answer=self.post(c["reviewer"],f"queue/{fid}/",{"status":status},"qa-review-test")
            self.assertEqual(answer.status_code,200,answer.content)
            self.assertEqual(Feedback.objects.get(pk=fid).status,status)
