# -*- coding: utf-8 -*-
"""定时备份 CLI（适合 Windows 任务计划程序 / cron 调用）。

用法（在项目根目录、venv 激活状态下）:
    python tools/scheduled_backup.py
    python tools/scheduled_backup.py --backup-dir backups/scheduled --keep-days 30
    python tools/scheduled_backup.py --include-uploads --encrypt-password 口令

加密口令也可用环境变量 ITSTUDY_BACKUP_PASSWORD 提供（避免出现在命令行历史）。
需确保 pg_dump 已加入 PATH（或通过 --pg-dump 指定绝对路径）。
"""
import argparse
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

from app.services.scheduled_backup import (  # noqa: E402
    BackupError, create_backup)


def main():
    parser = argparse.ArgumentParser(description='ITstudy 定时备份（数据库 + 可选上传文件）')
    parser.add_argument('--backup-dir', default=os.path.join(BASE_DIR, 'backups', 'scheduled'),
                        help='备份输出目录（默认 backups/scheduled）')
    parser.add_argument('--include-uploads', action='store_true',
                        help='同时打包 static/uploads 上传文件')
    parser.add_argument('--encrypt-password', default='',
                        help='加密口令（也可用环境变量 ITSTUDY_BACKUP_PASSWORD）')
    parser.add_argument('--keep-days', type=int, default=30,
                        help='保留天数，超过的定时备份自动清理（0 不清理）')
    parser.add_argument('--pg-dump', default='', help='pg_dump 可执行文件路径')
    args = parser.parse_args()
    password = args.encrypt_password or os.environ.get('ITSTUDY_BACKUP_PASSWORD', '')
    try:
        path = create_backup(
            args.backup_dir,
            include_uploads=args.include_uploads,
            encrypt_password=password,
            keep_days=args.keep_days,
            pg_dump_path=args.pg_dump or None,
            base_dir=BASE_DIR,
        )
    except BackupError as exc:
        print(f'备份失败: {exc}', file=sys.stderr)
        return 1
    print(f'备份完成: {path}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
