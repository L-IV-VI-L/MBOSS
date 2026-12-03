"""部署工具反例：失效清单、路径与维护互斥不能通过成功路径蒙混过关。"""

from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from deploy.release import package, verify_release
from deploy.runtime import runtime_lease, safe_directory
from deploy.snapshot import create_snapshot, restore_rehearsal, verify_snapshot
from deploy.serve import verify_versions


class DeploymentToolTests(unittest.TestCase):
    """使用本次创建的临时根，不扫描或清理真实运行目录。"""

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.source = self.root / 'source'
        for directory in ('backend/config', 'backend/tests', 'backend/.venv', 'frontend/dist/assets', 'deploy', 'docs'):
            (self.source / directory).mkdir(parents=True)
        for name in ('backend/manage.py', 'backend/config/prod.py', 'backend/tests/test_secret.py', 'backend/.venv/ignore.py', 'frontend/dist/index.html', 'frontend/dist/assets/app.js', 'frontend/package.json', 'frontend/package-lock.json'):
            (self.source / name).write_text('fixture', encoding='utf-8')
        (self.source / 'backend/.env').write_text('PRIVATE', encoding='utf-8')
        (self.source / 'docs/local-deployment.md').write_text('local rehearsal guide', encoding='utf-8')
        self.output = self.root / 'release'

    def test_release_excludes_secrets_tests_and_environment(self):
        package(self.source, self.output)
        files = verify_release(self.output)['files']
        self.assertIn('web/index.html', files)
        self.assertIn('docs/local-deployment.md', files)
        self.assertNotIn('backend/.env', files)
        self.assertNotIn('backend/.venv/ignore.py', files)
        self.assertNotIn('backend/tests/test_secret.py', files)

    def test_release_tamper_is_rejected(self):
        package(self.source, self.output)
        (self.output / 'web/index.html').write_text('changed', encoding='utf-8')
        with self.assertRaises(ValueError):
            verify_release(self.output)

    def test_only_the_runtime_ocr_script_is_included(self):
        folder = self.source / 'backend/apps/pm/services'
        folder.mkdir(parents=True)
        for name in ('gsv_ocr_engine.ps1', 'local-debug.ps1'):
            (folder / name).write_text('# 模拟文件', encoding='utf-8')
        package(self.source, self.output)
        files = verify_release(self.output)['files']
        self.assertIn('backend/apps/pm/services/gsv_ocr_engine.ps1', files)
        self.assertNotIn('backend/apps/pm/services/local-debug.ps1', files)

    def test_release_extra_file_and_overwrite_are_rejected(self):
        package(self.source, self.output)
        with self.assertRaises(ValueError):
            package(self.source, self.output)
        (self.output / '.env').write_text('unexpected', encoding='utf-8')
        with self.assertRaises(ValueError):
            verify_release(self.output)

    def test_frontend_sourcemap_is_not_published(self):
        (self.source / 'frontend/dist/assets/app.js.map').write_text('source', encoding='utf-8')
        with self.assertRaises(ValueError):
            package(self.source, self.output)

    def test_startup_rejects_drifted_dependency(self):
        (self.source / 'backend/requirements.lock.txt').write_text('waitress==0.0.0\n', encoding='utf-8')
        with self.assertRaises(RuntimeError):
            verify_versions(self.source)

    def test_lease_rejects_second_holder_then_releases(self):
        with runtime_lease(self.root / 'runtime'):
            with self.assertRaises(RuntimeError):
                with runtime_lease(self.root / 'runtime'):
                    self.fail('不能重复取得运行租约。')
        with runtime_lease(self.root / 'runtime'):
            pass

    def test_backup_rejects_running_service_before_dump(self):
        with runtime_lease(self.root / 'runtime'):
            with self.assertRaises(RuntimeError):
                create_snapshot(runtime=self.root / 'runtime', output=self.root / 'snapshot', database='mboss_test', mysql_bin=self.root, options=self.root / 'missing.ini')
        self.assertFalse((self.root / 'snapshot').exists())

    def test_relative_and_parent_paths_are_rejected(self):
        for path in (Path('relative'), self.root / '..' / 'outside'):
            with self.assertRaises(ValueError):
                safe_directory(path)

    def test_restore_cannot_target_development_database(self):
        with self.assertRaises(ValueError):
            restore_rehearsal(snapshot=self.root, runtime=self.root / 'runtime', database='mboss_dev', mysql_bin=self.root, options=self.root / 'missing.ini', connection=None)

    def test_restore_cannot_overwrite_existing_runtime(self):
        with self.assertRaises(ValueError):
            restore_rehearsal(snapshot=self.root, runtime=self.root, database='mboss_restore_test_012345abcdef', mysql_bin=self.root, options=self.root / 'missing.ini', connection=None)

    def test_snapshot_changed_and_extra_blobs_are_rejected(self):
        folder = self.root / 'snapshot'
        folder.mkdir()
        (folder / 'database.sql').write_bytes(b'fixture')
        manifest = {'format': 1, 'files': {'database.sql': sha256(b'fixture').hexdigest()}}
        (folder / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        verify_snapshot(folder)
        (folder / 'database.sql').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            verify_snapshot(folder)
        (folder / 'database.sql').write_bytes(b'fixture')
        (folder / 'unexpected').write_bytes(b'extra')
        with self.assertRaises(ValueError):
            verify_snapshot(folder)
