"""在 Linux 上从本次新建的独立 Compose 项目验证安装、管理员登录及重启持久化。"""

from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import sys
import tempfile
from urllib.request import build_opener, HTTPSHandler, HTTPCookieProcessor, Request


def authenticate(url, ca, username, password, *, first=False, replacement=None):
    """通过受信任的同源 HTTPS 站点获取 CSRF、登录并验证身份。"""
    client = build_opener(HTTPSHandler(context=ssl.create_default_context(cafile=str(ca))),
                          HTTPCookieProcessor(CookieJar()))
    with client.open(url + '/assistant', timeout=15) as page:
        assert b'<html' in page.read()
    def post(action, data):
        with client.open(url + '/api/core/auth/csrf/', timeout=10) as result:
            token = json.load(result)['csrf_token']
        req = Request(url + '/api/core/auth/' + action, data=json.dumps(data).encode(), headers={
            'Content-Type': 'application/json', 'X-CSRFToken': token, 'Origin': url})
        return client.open(req, timeout=15)
    with post('login/', dict(username=username, password=password)) as reply:
        row = json.load(reply)
        assert row['username'] == username and row['must_change_password'] is first
    if replacement:
        with post('password/', dict(old_password=password, password=replacement)):
            pass
    else:
        with client.open(url + '/api/core/auth/me/', timeout=10) as reply:
            assert json.load(reply)['username'] == username


def bootstrap(command, password):
    """使用一次性伪终端完成正式管理命令的两次隐藏输入。"""
    import pty
    import select
    import time
    pid, fd = pty.fork()
    if pid == 0:
        os.execvp(command[0], command)
    try:
        pending = b''
        for prompt in ('设置密码：', '再次输入：'):
            deadline = time.monotonic() + 60
            while prompt.encode() not in pending:
                timeout = deadline - time.monotonic()
                if timeout <= 0 or not select.select([fd], [], [], timeout)[0]:
                    raise RuntimeError('管理员初始化等待终端超时。')
                pending += os.read(fd, 4096)
            pending = b''
            os.write(fd, password.encode() + b'\n')
        while True:
            try:
                if not os.read(fd, 4096):
                    break
            except OSError:
                break
    finally:
        os.close(fd)
        _, status = os.waitpid(pid, 0)
    if os.waitstatus_to_exitcode(status):
        raise RuntimeError('管理员初始化失败。')


def main():
    """编排前始终新建项目名和配置，清理只触及这次测试创建的资源。"""
    root = Path(__file__).resolve().parents[2]
    os.chdir(root)
    name = 'mboss-test-' + secrets.token_hex(6)
    first, second = (secrets.token_urlsafe(32) + '2a!' for _ in range(2))
    with tempfile.TemporaryDirectory() as folder:
        config = Path(folder) / '.env.docker.local'
        subprocess.run([sys.executable, 'deploy/configure.py', 'docker', '--file', str(config)], check=True)
        with socket.socket() as port_probe:
            port_probe.bind(('127.0.0.1', 0))
            port = port_probe.getsockname()[1]
        os.environ['MBOSS_HTTPS_PORT'] = str(port)
        dc = ['docker','compose','-p',name,'--env-file',str(config)]
        def run(*args):
            subprocess.run(dc + list(args), check=True)
        try:
            run('config', '--quiet')
            run('build', 'web', 'api')
            run('up', '-d', '--wait', 'db')
            for args in [('migrate','--noinput'), ('sync_modules','--apply'), ('publish_workbench','--apply','--enable'),
                         ('sync_job_roles',), ('sync_job_roles','--apply'), ('sync_job_roles',)]:
                run('run', '--rm', '-T', 'manage', *args)
            bootstrap(dc + ['run','--rm','manage','bootstrap_admin','--username','install-check'], first)
            run('up', '-d', '--wait', 'web', 'api')
            ca = Path(folder) / 'root.crt'
            run('cp', 'web:/data/caddy/pki/authorities/local/root.crt', str(ca))
            url = f'https://localhost:{port}'
            authenticate(url, ca, 'install-check', first, first=True, replacement=second)
            run('stop', 'api', 'db')
            run('up', '-d', '--wait', 'db', 'web', 'api')
            authenticate(url, ca, 'install-check', second)
            print('HTTPS 登录、首次改密及重启后登录通过。')
        finally:
            run('down', '--volumes', '--remove-orphans')


if __name__ == '__main__':
    main()
