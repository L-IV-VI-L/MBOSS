"""仅在已核实的本机实例创建随机测试库；结束后清理临时库和授权。

默认执行完整后端测试；--frontend 仅运行真实浏览器联验夹具，要求先构建前端。
--frontend-preview 打开临时账号的可见浏览器，关闭窗口或四小时后清理隔离库。
--business-browser 和 --business-preview 运行独立业务页面的自动联验与可见预览。
读取本地忽略目录的维护凭证，不输出凭证，不迁移或初始化开发库。
"""

import argparse
import base64
import json
import os
import re
import secrets
import subprocess
import sys
from pathlib import Path
import pymysql
from dotenv import dotenv_values
root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--frontend', action='store_true', help='使用隔离测试库运行前端真实浏览器联验')
parser.add_argument('--frontend-preview', action='store_true', help='打开可见浏览器预览，关闭窗口后清理临时库')
parser.add_argument('--business-browser', action='store_true', help='联验项目管理和 HR 页面')
parser.add_argument('--business-preview', action='store_true', help='打开项目管理和 HR 的隔离预览')
parser.add_argument('--deployment', action='store_true', help='使用已构建发布包验证生产 Waitress、HTTPS 和隔离恢复')
parser.add_argument('--release', type=Path, help='部署验证使用的发布目录，必须通过完整性检查')
options = parser.parse_args()
if sum((options.frontend, options.frontend_preview, options.deployment, options.business_browser, options.business_preview)) > 1:
    parser.error('浏览器、可见预览和部署验证只能选择一种。')
if options.deployment and not options.release or options.release and not options.deployment:
    parser.error('--deployment 与 --release 必须一起使用。')
frontend_mode = options.frontend or options.frontend_preview or options.deployment
business_mode = options.business_browser or options.business_preview
labels = [
    'kit',
    'apps.core.tests',
    'apps.org.tests',
    'apps.rbac.tests',
    'apps.infra.tests',
    'apps.hr.tests',
    'apps.pm.tests',
    'apps.finance.tests',
    'apps.assistant.tests.test_knowledge',
    'apps.assistant.tests.test_mysql_roles',
]
if frontend_mode:
    labels = ['apps.core.tests.frontend_browser']
elif business_mode:
    labels = ['apps.pm.tests.business_browser']
if frontend_mode and not (root / 'frontend/dist/index.html').is_file():
    raise SystemExit('请先在 frontend 执行 npm run build。')
if business_mode and not (root / '.cache/business-preview/build/business-preview.html').is_file():
    raise SystemExit('请先构建业务预览产物，命令见 frontend/README.md。')
config = dotenv_values(root / '.env')
admin = json.loads((root / 'var/mysql/admin.json').read_text(encoding='utf-8'))
test_name = 'mboss_model_test_' + secrets.token_hex(6)
assert re.fullmatch(r'mboss_model_test_[a-f0-9]{12}', test_name)
environment = os.environ.copy()
# 模型、浏览器及部署演练一律禁止读取或使用真实的外部模型密钥。
environment['MBOSS_ASSISTANT_DEEPSEEK'] = '0'
environment['MBOSS_BROWSER_PREVIEW'] = '1' if options.frontend_preview else '0'
environment['MBOSS_BUSINESS_VISIBLE'] = '1' if options.business_preview else '0'
# 随机库中的薪资仅用本次夹具密钥，和开发或生产密钥分离。
environment['MBOSS_PAYROLL_ACTIVE_KEY'] = 'isolated-v1'
environment['MBOSS_PAYROLL_KEYS'] = json.dumps({'isolated-v1': base64.b64encode(secrets.token_bytes(32)).decode('ascii')})
environment['MBOSS_HR_IDENTITY_LOOKUP_KEY'] = base64.b64encode(secrets.token_bytes(32)).decode('ascii')
environment['MBOSS_DEPLOYMENT_CHECK'] = '1' if options.deployment else '0'
if options.release:
    environment['MBOSS_RELEASE_ROOT'] = str(options.release.absolute())
environment['DB_TEST_NAME'] = test_name
environment['DJANGO_SETTINGS_MODULE'] = 'config.settings.dev'
for key in ('DB_NAME', 'DB_USER', 'DB_PASSWORD'):
    environment[key] = config[key]
environment['DB_HOST'] = '127.0.0.1'
environment['DB_PORT'] = '3307'
if config['DB_NAME'] != 'mboss_dev' or config['DB_USER'] != 'mboss_dev':
    raise SystemExit('This runner only supports the isolated local development setup.')
with pymysql.connect(host='127.0.0.1', port=3307, user='root', password=admin['password'], autocommit=True) as connection:
    with connection.cursor() as cursor:
        cursor.execute('SELECT @@datadir')
        if Path(cursor.fetchone()[0]).resolve() != (root / 'var/mysql/data').resolve():
            raise SystemExit('Refusing to modify a different MySQL instance.')
        cursor.execute(f'GRANT ALL PRIVILEGES ON `{test_name}`.* TO %s@%s', (config['DB_USER'], '127.0.0.1'))
    try:
        result = subprocess.run([sys.executable, 'manage.py', 'test', *labels, '--noinput', '--verbosity', '1'], cwd=root / 'backend', env=environment)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f'DROP DATABASE IF EXISTS `{test_name}`')
            cursor.execute(f'REVOKE ALL PRIVILEGES ON `{test_name}`.* FROM %s@%s', (config['DB_USER'], '127.0.0.1'))
        print('Temporary model test database and its grants cleaned up.')
sys.exit(result.returncode)
