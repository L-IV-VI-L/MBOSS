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
config = dotenv_values(root / '.env')
admin = json.loads((root / 'var/mysql/admin.json').read_text(encoding='utf-8'))
test_name = 'mboss_model_test_' + secrets.token_hex(6)
assert re.fullmatch(r'mboss_model_test_[a-f0-9]{12}', test_name)
environment = os.environ.copy()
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
        result = subprocess.run([sys.executable, 'manage.py', 'test', 'kit', 'apps.core.tests', 'apps.org.tests', 'apps.rbac.tests', 'apps.infra.tests', '--noinput', '--verbosity', '1'], cwd=root / 'backend', env=environment)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f'DROP DATABASE IF EXISTS `{test_name}`')
            cursor.execute(f'REVOKE ALL PRIVILEGES ON `{test_name}`.* FROM %s@%s', (config['DB_USER'], '127.0.0.1'))
        print('Temporary model test database and its grants cleaned up.')
sys.exit(result.returncode)
