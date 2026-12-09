"""离线测试检索、引用与供应商边界；无外网请求、无业务数据。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from ..services import knowledge, provider

MANUAL = Path(__file__).resolve().parents[1] / "manual.md"


class KnowledgeTest(unittest.TestCase):
    def setUp(self):
        self.articles = knowledge.load_manual(MANUAL)

    def test_short_terms_and_citations(self):
        for query, match in {"工资条":"own-payroll", "回款原单":"cash-receipt",
                             "导入考勤":"attendance-upload", "主播截图":"gsv-entry"}.items():
            answer, sources = knowledge.lookup(query, [self.articles[match]])
            self.assertEqual(sources[0]["id"], match)
            self.assertIn(self.articles[match].title, answer)

    def test_no_evidence(self):
        for query in ("飞船发射", "工资", "怎么核销"):
            self.assertEqual(knowledge.lookup(query, [self.articles["quick-start"]])[1], [])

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
