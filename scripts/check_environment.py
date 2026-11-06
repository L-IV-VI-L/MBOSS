import json
import os
import sys
from importlib.metadata import version
from pathlib import Path
import pymysql
from dotenv import load_dotenv
root = Path(__file__).resolve().parents[1]
load_dotenv(root / '.env')
if sys.version_info[:2] != (3, 13):
    raise SystemExit('Python 3.13 is required')
print('Python:', sys.version.split()[0])
for package in ('Django', 'djangorestframework', 'PyMySQL', 'waitress', 'APScheduler', 'openpyxl', 'python-dotenv'):
    print(f'{package}: {version(package)}')
with pymysql.connect(host=os.environ['DB_HOST'], port=int(os.environ['DB_PORT']), user=os.environ['DB_USER'], password=os.environ['DB_PASSWORD'], database=os.environ['DB_NAME'], charset='utf8mb4', connect_timeout=5) as connection:
    with connection.cursor() as cursor:
        cursor.execute('SELECT VERSION(), DATABASE(), @@character_set_connection, @@port')
        info = cursor.fetchone()
        if not info[0].startswith('8.4.') or info[1] != 'mboss_dev' or info[2] != 'utf8mb4':
            raise SystemExit('Unexpected development database configuration')
        print('MySQL:', json.dumps(info))
        cursor.execute('SELECT @@datadir')
        if Path(cursor.fetchone()[0]).resolve() != (root / 'var/mysql/data').resolve():
            raise SystemExit('Unexpected MySQL data directory')
        print('MySQL data directory: var/mysql/data')
        cursor.execute('SHOW TABLES')
        print('Application tables:', len(cursor.fetchall()))
print('Development environment check passed.')
