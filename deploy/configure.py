"""为一台新主机生成独立配置，只创建新文件。部署和恢复时沿用原密钥。"""

import argparse
from base64 import b64encode
from getpass import getpass
import json
import os
from pathlib import Path
import re
import secrets


def secret_key():
    """工资加密和身份查重各需独立的 32 字节密钥。"""
    return b64encode(secrets.token_bytes(32)).decode('ascii')


def quoted(value):
    """用单引号保存字面值，兼容 Compose 和关闭插值的 python-dotenv。"""
    if not value or any(ord(c) < 32 for c in value):
        raise ValueError('配置值不能为空或包含控制字符。')
    return "'" + value.replace('\\', '\\\\').replace("'", "\\'") + "'"


def create(path, host, mode, runtime, db_host, db_port, db_password):
    """生成按部署方式选择的变量，绝不覆盖已有配置。"""
    if not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?', host):
        raise ValueError('站点填写单个域名或 IPv4 地址，端口另设。')
    values = dict(MBOSS_HOST=host, DJANGO_ALLOWED_HOSTS=host,
                  DJANGO_SECRET_KEY=secrets.token_urlsafe(56), DB_NAME='mboss',
                  DB_USER='mboss', DB_PASSWORD=db_password, DB_HOST=db_host, DB_PORT=str(db_port),
                  MBOSS_RUNTIME_ROOT=runtime, MBOSS_PAYROLL_ACTIVE_KEY='v1',
                  MBOSS_PAYROLL_KEYS=json.dumps({'v1': secret_key()}, separators=(',', ':')),
                  MBOSS_HR_IDENTITY_LOOKUP_KEY=secret_key())
    if mode == 'docker':
        values['MYSQL_ROOT_PASSWORD'] = secrets.token_hex(32)
    content = ''.join(f'{name}={quoted(value)}\n' for name, value in values.items())
    # 权限从创建起生效；Windows 上由承载目录的 NTFS ACL 控制。
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8', newline='\n') as out:
        out.write(content)


def main():
    """原生库账号由 DBA 创建，密码通过终端隐藏输入。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('docker', 'native'))
    parser.add_argument('--file', required=True, type=Path)
    parser.add_argument('--host', default='localhost')
    parser.add_argument('--runtime', type=Path)
    parser.add_argument('--db-host', default='127.0.0.1')
    parser.add_argument('--db-port', type=int, default=3306)
    args = parser.parse_args()
    docker = args.mode == 'docker'
    if not docker and (not args.runtime or not args.runtime.is_absolute()):
        parser.error('原生模式必须指定 --runtime 绝对路径。')
    if not 1 <= args.db_port <= 65535:
        parser.error('数据库端口超出范围。')
    if args.file.exists():
        parser.error('已有配置，已停止；升级或恢复请沿用原文件。')
    create(args.file, args.host, args.mode, '/var/lib/mboss' if docker else args.runtime.as_posix(),
           'db' if docker else args.db_host, 3306 if docker else args.db_port,
           secrets.token_hex(32) if docker else getpass('已有 MySQL 应用账号 mboss 的密码：'))
    print('配置已创建，请将其保存在受保护的目录并加密备份。')


if __name__ == '__main__':
    main()
