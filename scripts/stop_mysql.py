import json
from pathlib import Path
import pymysql
root = Path(__file__).resolve().parents[1]
password = json.loads((root / '.tools/mysql/admin.json').read_text(encoding='utf-8'))['password']
with pymysql.connect(host='127.0.0.1', port=3307, user='root', password=password, connect_timeout=5) as connection:
    with connection.cursor() as cursor:
        cursor.execute('SELECT @@datadir')
        if Path(cursor.fetchone()[0]).resolve() != (root / '.tools/mysql/data').resolve():
            raise SystemExit('Refusing to stop a different MySQL instance')
        cursor.execute('SHUTDOWN')
print('MBOSS development MySQL shutdown requested.')
