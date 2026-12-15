"""离线测试检索、引用与供应商边界；无外网请求、无业务数据。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ..services import knowledge, provider, rag

MANUAL = Path(__file__).resolve().parents[1] / "manual.md"


class KnowledgeTest(unittest.TestCase):
    def setUp(self):
        self.articles = knowledge.load_manual(MANUAL)

    def test_short_terms_and_citations(self):
        for query, match in {"如何分配角色":"roles-and-accounts", "工资条":"own-payroll", "回款原单":"cash-receipt",
                             "导入考勤":"attendance-upload", "主播截图":"gsv-entry"}.items():
            answer, sources = knowledge.lookup(query, [self.articles[match]])
            self.assertEqual(sources[0]["id"], match)
            self.assertIn(self.articles[match].title, answer)

    def test_no_evidence(self):
        for query in ("飞船发射", "工资", "怎么核销"):
            self.assertEqual(knowledge.lookup(query, [self.articles["quick-start"]])[1], [])

    @patch.object(rag, "engine", return_value=None)
    def test_web_tasks_point_to_authorized_chapter_and_real_action(self, _engine):
        """核对日常提问、同页面多种操作和权限收窄后的结果。"""
        for question, key, action in (
            ("新建部门没有部门编码怎么填", "department-create", "自动生成的部门编码"),
            ("如何一键上传员工花名册并沿用原工号", "roster-upload", "工号直接作为系统工号"),
            ("花名册导入时实习生没有工号怎么办", "roster-upload", "预生成工号"),
            ("上传花名册找不到直属上级", "roster-upload", "逐行勾选「暂不绑定」"),
            ("岗位编码在哪里看", "position-create", "展开所属部门"),
            ("我第一次登录，应该从哪里开始？", "quick-start", "Ctrl + K"),
            ("新密码至少要几位", "quick-start", "至少 8 位"),
            ("如何查使用手册？", "assistant-guide", "使用手册"),
            ("手册怎么查", "assistant-guide", "使用手册"),
            ("核对回款", "cash-receipt", "到账凭证号"),
            ("出勤版本", "payroll-attendance-basis", "工资原单"),
            ("请问下如何查看工资", "own-payroll", "工资所属月"),
            ("怎么报销", "expense-submit", "填写报销单"),
            ("项目档案里怎么标记健康灯？", "project-health", "提交提报"),
            ("灯怎么没变色", "project-health", "待复核"),
            ("项目怎么加人？", "project-people", "关联人员"),
            ("每天排班怎么复用到多天", "shift-repeat", "生成 N 条草稿"),
            ("调岗后排班不能发布怎么办", "shift-staffing-review", "确认任职变更"),
            ("项目月度目标怎么填", "project-monthly-target", "填报月度目标"),
            ("原来的项目月预算在哪", "project-monthly-target", "查看目标分解"),
            ("排班没有可排人员", "shift-candidates", "其他直播间"),
            ("月度 GSV 怎么更正？", "brand-statement", "登记品牌更正单"),
            ("项目扣罚怎么登记？", "project-penalty", "保存扣罚"),
            ("本月销售费用怎么修改", "project-sales-expense", "更正费用"),
            ("如何打开个人收入日历", "income-calendar", "查询收入"),
            ("月度业绩归属没法选结算单", "project-month-basis", "财务确认结算"),
            ("怎么打开项目档案？", "project-archive", "查看项目详情"),
            ("保存的方案怎么删？", "scheme-library", "确认删除"),
            ("绩效方案不能编辑", "scheme-library", "复制为新方案"),
            ("已发布的绩效方案怎么改？", "scheme-draft", "复制为草稿"),
            ("项目角色方案如何删除草稿", "scheme-draft", "删除草稿"),
            ("绩效核算找不到主播怎么办", "role-month-review", "核对当月来源"),
            ("主播在项目名单和直播间都有，提成会重复吗", "role-month-review", "候选人只列一次"),
            ("手机上怎么查项目月收入台账的当月扣罚", "income-phone", "查看依据"),
            ("手机台账找不到项目编号", "income-phone", "仅看关键字段"),
            ("怎么改部门奖金与奖扣方案", "reward-template", "保存新版本"),
            ("手工绩效调整在哪", "performance-adjustment", "登记绩效调整"),
            ("工资试算怎么选绩效和奖扣？", "payroll-sources", "全选本月奖扣"),
        ):
            with self.subTest(question=question):
                first = rag.select(question, self.articles)[0]
                self.assertEqual(first.key, key)
                self.assertIn(action, first.body)
                self.assertEqual(rag.select(question, {k:v for k,v in self.articles.items() if k != key}), [])

    @patch.object(rag, "engine", return_value=None)
    def test_employee_number_and_regularization_in_roster(self, _engine):
        for question, expected in (
            ("工号自动生成规则", "jgzs20261215"),
            ("怎么改工号", "编辑档案"),
            ("转正后怎么修改工号", "编辑档案"),
            ("正式工号怎么填", "正式工号选填"),
        ):
            with self.subTest(question=question):
                chapter = rag.select(question, self.articles)[0]
                self.assertEqual(chapter.key, "employee-number")
                self.assertEqual(chapter.routes, ("/hr/employees",))
                self.assertIn(expected, rag.excerpt(question, chapter))

    @patch.object(rag, "engine", return_value=None)
    def test_roster_optional_fields_with_short_queries(self, _engine):
        for question, expected in (
            ("实习生没有工号", "预生成工号"),
            ("上级在同表可以吗", "上级可排在下属之后"),
            ("找不到直属上级", "暂不绑定"),
        ):
            with self.subTest(question=question):
                chapter = rag.select(question, self.articles)[0]
                self.assertEqual(chapter.key, "roster-upload")
                self.assertIn(expected, rag.excerpt(question, chapter))

    def test_cached_terms_respect_scope_and_revision(self):
        entry = self.articles["project-health"]
        self.assertEqual(knowledge.search("项目健康灯", [entry]), [entry])
        self.assertEqual(knowledge.search("项目健康灯", [self.articles["quick-start"]]), [])
        updated = knowledge.parse_manual("## 最新操作\n<!-- kb:project-health -->\n[页面](/pm/projects)")["project-health"]
        self.assertEqual(knowledge.search("项目健康灯", [updated]), [])

    def test_revisions_change_only_for_edited_chapter(self):
        text = MANUAL.read_text(encoding="utf8")
        modified = knowledge.parse_manual(text + "\n经办人补齐凭据。\n")
        changed = [k for k in self.articles if modified[k].revision != self.articles[k].revision]
        self.assertEqual(changed, ["expense-submit"])

    def test_duplicate_id_rejected(self):
        with self.assertRaises(ValueError):
            knowledge.parse_manual("## A\n<!-- kb:same -->\n[示例](/)\n## B\n<!-- kb:same -->\n[示例](/)")

    def test_every_citation_same_origin_and_version(self):
        self.assertGreaterEqual(len(self.articles), 12)
        for article in self.articles.values():
            self.assertIn(article.path, article.routes)
            self.assertNotIn("//", article.path)
            self.assertEqual(len(article.revision), 16)


class ExternalBoundaryTest(unittest.TestCase):
    def test_5174_key_file_is_reloaded_and_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "assistant.env"
            variables = {"MBOSS_ASSISTANT_DEEPSEEK": "1", "MBOSS_ASSISTANT_LOCAL_KEY_FILE": str(target),
                         "DEEPSEEK_API_KEY": "old-fixture"}
            with patch.dict(os.environ, variables, clear=True):
                self.assertFalse(provider.enabled())
                target.write_text("DEEPSEEK_API_KEY=synthetic-key", encoding="utf-8-sig")
                self.assertEqual(provider.configured_key(), "synthetic-key")
                target.write_text("DEEPSEEK_API_KEY=", encoding="utf-8")
                self.assertFalse(provider.enabled())

    def test_disabled_has_no_call(self):
        with patch.dict(os.environ, {"MBOSS_ASSISTANT_DEEPSEEK":"0"}, clear=True):
            self.assertEqual(provider.introduction(lambda *a, **k: self.fail("意外外发")), ("",False))

    def test_provider_uses_only_canned_vocabulary_and_flash(self):
        @contextlib.contextmanager
        def transport(req, timeout):
            self.assertEqual(req.full_url, "https://api.deepseek.com/chat/completions")
            body = json.loads(req.data)
            self.assertEqual(body["model"], "deepseek-flash")
            self.assertNotIn("tools", body)
            self.assertEqual(len(body["messages"]), 2)
            self.assertNotIn("test-local-fixture", json.dumps(body))
            self.assertEqual(timeout, 5)
            yield io.BytesIO(b'{"choices":[{"message":{"content":"2"}}]}')
        with patch.dict(os.environ, {"MBOSS_ASSISTANT_DEEPSEEK":"1","DEEPSEEK_API_KEY":"test-local-fixture"}, clear=True):
            self.assertEqual(provider.introduction(transport), (provider.SAFE_INTRO, True))

    def test_invalid_model_output_or_transport_falls_back(self):
        @contextlib.contextmanager
        def invalid(*a, **k):
            yield io.BytesIO(b'{"choices":[{"message":{"content":"https://example.com"}}]}')
        def offline(*a, **k):
            raise TimeoutError
        with patch.dict(os.environ, {"MBOSS_ASSISTANT_DEEPSEEK":"1","DEEPSEEK_API_KEY":"fixture"}, clear=True):
            self.assertEqual(provider.introduction(invalid), ("", False))
            self.assertEqual(provider.introduction(offline), ("", False))
