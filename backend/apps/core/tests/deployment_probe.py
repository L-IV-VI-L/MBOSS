"""显式本机部署演练：临时 HTTPS 前置器、生产 Waitress、离线快照和新库恢复。

此 HTTP 前置器仅是回环测试夹具，不是生产 Web 服务器或 IIS 替代品。
临时自签证书不安装到系统信任库，凭证/文件/库均由本次夹具回收。
"""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone as utc_timezone
from hashlib import sha256
from http.client import HTTPConnection
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPSHandler, HTTPCookieProcessor, Request, build_opener, urlopen

import pymysql
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from django.conf import settings


def private_directory(path):
    """先收紧本次新建目录的 ACL，再写入测试密钥；不修改上级或系统目录。"""
    path.mkdir()
    if os.name == 'nt':
        sid = subprocess.check_output(['powershell', '-NoProfile', '-NonInteractive', '-Command',
                                       '[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value'], text=True).strip()
        if not re.fullmatch(r'S-1-[0-9-]+', sid):
            raise RuntimeError('不能确认测试目录所有者。')
        result = subprocess.run(['icacls', str(path), '/inheritance:r', '/grant:r', f'*{sid}:(OI)(CI)F'], capture_output=True)
        if result.returncode:
            raise RuntimeError('不能隔离测试密钥目录。')
    else:
        path.chmod(0o700)


def certificates(directory):
    """生成仅 1 天有效、只含本机名称/IP 的测试证书，不写入发布包。"""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'MBOSS local rehearsal')])
    now = datetime.now(utc_timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost'), x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = directory / 'local.pem', directory / 'local.key'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert_path, key_path


def option_file(path, *, user, password):
    """MySQL option file 的引号和反斜杠显式转义，内容不打印。"""
    def quoted(value):
        if '\n' in value or '\r' in value:
            raise ValueError('测试连接值包含换行。')
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
    path.write_text('[client]\nhost=127.0.0.1\nport=3307\nprotocol=tcp\nuser=' + quoted(user) + '\npassword=' + quoted(password) + '\n', encoding='utf-8')
    return path


@contextmanager
def waitress_process(release, environment):
    """只持有并终止本次创建的进程，不通过端口扫描杀死其他服务。"""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    command = [sys.executable, str(release / 'deploy/serve.py'), '--port', str(port)]
    result = subprocess.run([*command, '--check'], cwd=release, env=environment, capture_output=True, timeout=30)
    if result.returncode:
        raise RuntimeError('发布包生产预检失败。')
    process = subprocess.Popen(command, cwd=release, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(80):
            if process.poll() is not None:
                raise RuntimeError('生产 Waitress 提前退出。')
            try:
                with urlopen(f'http://127.0.0.1:{port}/api/infra/health/', timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError('生产 Waitress 未能监听。')
        yield port
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=15)


@contextmanager
def https_front(release, port, cert_path, key_path):
    """测试静态白名单与 HTTPS 同源转发，拒绝目录浏览及运行文件路径。"""
    web = (release / 'web').resolve()

    class Handler(BaseHTTPRequestHandler):
        """只在回环监听，固定上游端口，不把请求日志写入测试输出。"""

        def log_message(self, *args):
            pass

        def respond(self):
            try:
                path = unquote(urlsplit(self.path).path, errors='strict')
                if '\\' in path or '\x00' in path or '..' in path.split('/'):
                    self.send_error(404); return
                if path.startswith('/api/'):
                    length = int(self.headers.get('Content-Length', '0'))
                    if length < 0 or length > 10 * 1024 * 1024:
                        self.send_error(413); return
                    headers = {key: value for key, value in self.headers.items()
                               if key.lower() not in {'connection', 'transfer-encoding', 'forwarded'} and not key.lower().startswith('x-forwarded-')}
                    upstream = HTTPConnection('127.0.0.1', port, timeout=60)
                    try:
                        upstream.request(self.command, self.path, body=self.rfile.read(length) if length else None, headers=headers)
                        response = upstream.getresponse()
                        body = response.read()
                        self.send_response(response.status)
                        for key, value in response.getheaders():
                            if key.lower() not in {'connection', 'transfer-encoding', 'server', 'date', 'content-length'}:
                                self.send_header(key, value)
                        self.send_header('Content-Length', str(len(body)))
                        self.end_headers()
                        if self.command != 'HEAD':
                            self.wfile.write(body)
                    finally:
                        upstream.close()
                    return
                if self.command not in {'GET', 'HEAD'}:
                    self.send_error(405); return
                if re.fullmatch(r'/(?:|login|password|accounts|roles|delegated-roles|departments|modules|files|audit|unavailable|dictionaries(?:/[0-9]+)?)', path):
                    target = web / 'index.html'
                elif path.startswith('/assets/'):
                    target = web / path.lstrip('/')
                else:
                    self.send_error(404); return
                if not target.resolve().is_relative_to(web) or not target.is_file():
                    self.send_error(404); return
                body = target.read_bytes()
                media = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml'}.get(target.suffix, 'application/octet-stream')
                self.send_response(200)
                self.send_header('Content-Type', media)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store' if target.name == 'index.html' else 'public, max-age=31536000, immutable')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.end_headers()
                if self.command != 'HEAD':
                    self.wfile.write(body)
            except (OSError, ValueError):
                # 无请求正文、Cookie 或异常原文进入输出；失败由调用端断言发现。
                self.close_connection = True

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = respond

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert_path, key_path)
    server.socket = tls.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'https://127.0.0.1:{server.server_port}'
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


def production_environment(environment, runtime, database, user, password):
    """剥离开发设置及遗留运行变量，只给生产子进程明确配置。"""
    result = {key: value for key, value in environment.items() if not key.startswith(('DB_', 'DJANGO_', 'MBOSS_'))}
    result.update(DJANGO_SETTINGS_MODULE='config.settings.prod', DJANGO_SECRET_KEY=secrets.token_urlsafe(64),
                  DJANGO_ALLOWED_HOSTS='127.0.0.1,localhost', MBOSS_RUNTIME_ROOT=str(runtime),
                  DB_NAME=database, DB_USER=user, DB_PASSWORD=password, DB_HOST='127.0.0.1', DB_PORT='3307')
    result['PYTHONDONTWRITEBYTECODE'] = '1'
    return result


def verify_deployment(case, *, root, runtime, environment):
    """复用 12 条浏览器流程，再做数据库/文件恢复后的真实登录与下载。"""
    sys.path.insert(0, str(root))
    from deploy.release import verify_release
    from deploy.snapshot import create_snapshot, restore_rehearsal
    from apps.core.models import User
    from apps.infra.services import private_files
    from apps.rbac.services.catalog import set_module_enabled
    from apps.rbac.services.registry import get_catalog
    release = Path(environment['MBOSS_RELEASE_ROOT'])
    verify_release(release)
    database = settings.DATABASES['default']
    case.assertRegex(database['NAME'], r'^mboss_model_test_[a-f0-9]{12}$')
    cache = root / '.cache'
    with TemporaryDirectory(prefix='deployment-', dir=cache) as work:
        work = Path(work)
        protected = work / 'secrets'
        private_directory(protected)
        cert, key = certificates(protected)
        tls = ssl.create_default_context(cafile=str(cert))
        service_env = production_environment(environment, runtime, database['NAME'], database['USER'], database['PASSWORD'])
        with waitress_process(release, service_env) as port, https_front(release, port, cert, key) as url:
            for path in ('/.env', '/uploads/private-files/example', '/manifest.json', '/backend/manage.py', '/assets/missing.js'):
                with case.assertRaises(HTTPError) as caught:
                    urlopen(url + path, context=tls)
                case.assertEqual(caught.exception.code, 404)
            with urlopen(url + '/api/core/auth/csrf/', context=tls) as response:
                case.assertIn('Secure', response.headers['Set-Cookie'])
                case.assertIn('HttpOnly', response.headers['Set-Cookie'])
                case.assertIn('max-age=3600', response.headers['Strict-Transport-Security'])
            # 已有 token 仍不能从其他来源登录；不为通过 HTTPS 测试而放松 Origin。
            outsider = build_opener(HTTPSHandler(context=tls), HTTPCookieProcessor(CookieJar()))
            with outsider.open(url + '/api/core/auth/csrf/') as response:
                csrf = json.load(response)['csrf_token']
            invalid = Request(url + '/api/core/auth/login/', data=b'{}', headers={
                'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'Origin': 'https://untrusted.invalid'})
            with case.assertRaises(HTTPError) as caught:
                outsider.open(invalid)
            case.assertEqual(caught.exception.code, 403)
            # 超限只发送声明头，验证 Waitress 在接收大正文前拒绝。
            connection = HTTPConnection('127.0.0.1', port, timeout=10)
            connection.putrequest('POST', '/api/infra/files/')
            connection.putheader('Content-Length', str(10 * 1024 * 1024 + 1)); connection.endheaders()
            case.assertEqual(connection.getresponse().status, 413); connection.close()
            busy_backup = work / 'must-not-backup'
            with case.assertRaises(RuntimeError):
                create_snapshot(runtime=runtime, output=busy_backup, database=database['NAME'], mysql_bin=root, options=protected / 'absent.ini')
            case.assertFalse(busy_backup.exists())
            browser_env = {**environment, 'MBOSS_FRONTEND_URL': url}
            node = root / '.tools/node-v24.22.2-win-x64/node.exe'
            result = subprocess.run([str(node), 'node_modules/@playwright/test/cli.js', 'test'], cwd=root / 'frontend', env=browser_env, timeout=240)
            case.assertEqual(result.returncode, 0, '生产 HTTPS 浏览器联验失败。')
        # 所有服务已停止后建立恢复证明文件；此后直到快照完成不再执行业务写入。
        actor = User.objects.get(username='browser_admin')
        set_module_enabled('infra', True, actor=actor, catalog=get_catalog())
        content = b'mboss-offline-restore-proof\n'
        private_files.upload(actor=actor, name='restore-proof.txt', stream=BytesIO(content), length=len(content))
        from apps.infra.models import PrivateFile
        proof = PrivateFile.objects.latest('pk')
        options = option_file(protected / 'source.ini', user=database['USER'], password=database['PASSWORD'])
        mysql_bin = root / '.tools/mysql-8.4.13-winx64/bin'
        snapshot = work / 'snapshot'
        create_snapshot(runtime=runtime, output=snapshot, database=database['NAME'], mysql_bin=mysql_bin, options=options)
        suffix = secrets.token_hex(6)
        restored, restore_user = 'mboss_restore_test_' + suffix, 'mboss_restore_' + suffix
        restore_password = secrets.token_urlsafe(32)
        admin = json.loads((root / 'var/mysql/admin.json').read_text(encoding='utf-8'))
        with pymysql.connect(host='127.0.0.1', port=3307, user='root', password=admin['password'], autocommit=True) as control:
            with control.cursor() as cursor:
                cursor.execute('SELECT @@datadir')
                case.assertEqual(Path(cursor.fetchone()[0]).resolve(), (root / 'var/mysql/data').resolve())
            created_db = created_user = False
            try:
                with control.cursor() as cursor:
                    cursor.execute(f'CREATE DATABASE `{restored}` CHARACTER SET utf8mb4'); created_db = True
                    cursor.execute('CREATE USER %s@%s IDENTIFIED BY %s', (restore_user, '127.0.0.1', restore_password)); created_user = True
                    cursor.execute(f'GRANT ALL PRIVILEGES ON `{restored}`.* TO %s@%s', (restore_user, '127.0.0.1'))
                restored_runtime = work / 'restored-runtime'
                restore_options = option_file(protected / 'restore.ini', user=restore_user, password=restore_password)
                empty_env = production_environment(environment, work / 'empty-preflight-runtime', restored, restore_user, restore_password)
                checked = subprocess.run([sys.executable, str(release / 'deploy/serve.py'), '--check'], env=empty_env, cwd=release,
                                         capture_output=True, timeout=30)
                case.assertNotEqual(checked.returncode, 0, '空数据库不得被服务启动隐式初始化。')
                # 外部 mysql 客户端将执行 DDL，验证连接不能持有导入前的 RR 快照。
                with pymysql.connect(host='127.0.0.1', port=3307, user=restore_user, password=restore_password, database=restored, autocommit=True) as restored_connection:
                    restore_rehearsal(snapshot=snapshot, runtime=restored_runtime, database=restored, mysql_bin=mysql_bin, options=restore_options, connection=restored_connection)
                    with restored_connection.cursor() as cursor:
                        cursor.execute('SELECT storage_key, sha256, size_bytes FROM infra_privatefile')
                        rows = cursor.fetchall()
                        case.assertGreaterEqual(len(rows), 2)
                        for storage_key, checksum, size in rows:
                            data = (restored_runtime / 'uploads/private-files' / storage_key).read_bytes()
                            case.assertEqual((sha256(data).hexdigest(), len(data)), (checksum, size))
                        cursor.execute('SELECT COUNT(*) FROM infra_auditlog')
                        case.assertGreater(cursor.fetchone()[0], 0)
                restored_env = production_environment(environment, restored_runtime, restored, restore_user, restore_password)
                # 生产密钥须从受保护配置恢复，不能随机换钥后把会话丢失误称完整恢复。
                restored_env['DJANGO_SECRET_KEY'] = service_env['DJANGO_SECRET_KEY']
                with waitress_process(release, restored_env) as port, https_front(release, port, cert, key) as url:
                    opener = build_opener(HTTPSHandler(context=tls), HTTPCookieProcessor(CookieJar()))
                    with opener.open(url + '/api/core/auth/csrf/') as response:
                        token = json.load(response)['csrf_token']
                    login = Request(url + '/api/core/auth/login/', data=json.dumps({'username': actor.username, 'password': environment['MBOSS_E2E_ADMIN_PASSWORD']}).encode(), headers={'Content-Type': 'application/json', 'X-CSRFToken': token, 'Referer': url + '/login'})
                    with opener.open(login) as response:
                        case.assertEqual(response.status, 200)
                    with opener.open(url + f'/api/infra/files/{proof.pk}/download/') as response:
                        case.assertEqual(response.read(), content)
                case.assertTrue((restored_runtime / 'logs/application.log').is_file())
                print('Local deployment: production HTTPS workflows, process restart and offline database/file restore passed.')
            finally:
                with control.cursor() as cursor:
                    if created_db:
                        cursor.execute(f'DROP DATABASE `{restored}`')
                    if created_user:
                        cursor.execute('DROP USER %s@%s', (restore_user, '127.0.0.1'))
                print('Restore rehearsal database and dedicated account cleaned up.')
