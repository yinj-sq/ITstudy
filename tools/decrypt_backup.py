# -*- coding: utf-8 -*-
"""解密管理端「加密备份」下载的 .zip.enc 文件，还原为普通 ZIP。

用法（在项目根目录、venv 激活状态下执行）:
    python tools/decrypt_backup.py backup_20261216_120000.zip.enc
    python tools/decrypt_backup.py backup_20261216_120000.zip.enc -o backup.zip
口令交互输入（不回显），也可用环境变量 ITSTUDY_BACKUP_PASSWORD 传入。
"""
import argparse
import getpass
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from app.services.backup_crypto import MAGIC, decrypt_file  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description='解密 ITstudy 加密备份文件')
    parser.add_argument('input', help='加密备份文件路径（.zip.enc）')
    parser.add_argument('-o', '--output', default='',
                        help='输出 ZIP 路径（默认去掉 .enc 后缀）')
    parser.add_argument('--password', default='',
                        help='解密口令（不推荐，默认交互输入）')
    args = parser.parse_args()

    if not os.path.isfile(args.input):
        print(f'文件不存在: {args.input}')
        return 1
    output = args.output
    if not output:
        output = args.input[:-4] if args.input.lower().endswith('.enc') \
            else args.input + '.zip'
    password = (args.password
                or os.environ.get('ITSTUDY_BACKUP_PASSWORD')
                or getpass.getpass('请输入备份加密口令: '))
    if not password:
        print('口令不能为空')
        return 1
    try:
        with open(args.input, 'rb') as f:
            head = f.read(len(MAGIC))
        if head != MAGIC:
            print('不是 ITstudy 加密备份文件（文件头不匹配）')
            return 1
    except OSError as exc:
        print(f'读取失败: {exc}')
        return 1
    try:
        decrypt_file(args.input, output, password)
    except Exception as exc:  # noqa: BLE001 — 口令错误/文件损坏给出可读提示
        print(f'解密失败（口令错误或文件损坏）: {exc}')
        return 1
    print(f'解密成功，已还原为: {output}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
