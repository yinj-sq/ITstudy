# -*- coding: utf-8 -*-
"""可选定时备份：pg_dump 全库转储 + 可选上传文件 + 可选 AES-256-GCM 加密。

供 CLI（tools/scheduled_backup.py）与测试调用；不依赖 Flask 请求上下文。
生成文件名：itstudy_backup_<YYYYmmdd_HHMMSS>.zip(.enc)
"""
import datetime
import os
import shutil
import subprocess
import tempfile
import zipfile

_ZIP_PREFIX = 'itstudy_backup_'
_LOG_DIRS = (
    'static/uploads',
    'static/homework',
    'static/submissions',
    'static/question_img',
)


class BackupError(RuntimeError):
    pass


def _default_db_config():
    from app.config import Config
    return {
        'host': Config.DB_HOST,
        'port': Config.DB_PORT,
        'name': Config.DB_NAME,
        'user': Config.DB_USER,
        'password': Config.DB_PASS,
    }


def run_pg_dump(dump_path, db_config, pg_dump_path=None, timeout=600):
    pg_dump = pg_dump_path or shutil.which('pg_dump')
    if not pg_dump:
        raise BackupError('未找到 pg_dump，请安装 PostgreSQL 客户端工具或将其加入 PATH')
    env = {**os.environ,
           'PGPASSWORD': str(db_config.get('password') or ''),
           'PGCLIENTENCODING': 'UTF8'}
    try:
        with open(dump_path, 'wb') as out_f:
            result = subprocess.run(  # nosec B603 - 参数列表，无 shell
                [pg_dump, '-h', str(db_config['host']), '-p', str(db_config['port']),
                 '-U', str(db_config['user']), '-d', str(db_config['name']),
                 '--no-owner', '--no-acl', '--format=plain'],
                stdout=out_f, stderr=subprocess.PIPE, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as exc:
        raise BackupError('pg_dump 执行超时') from exc
    except OSError as exc:
        raise BackupError(f'pg_dump 启动失败: {exc}') from exc
    if result.returncode != 0:
        err = (result.stderr or b'').decode('utf-8', 'replace')[:500]
        raise BackupError(f'pg_dump 失败（退出码 {result.returncode}）: {err}')
    return dump_path


def create_backup(backup_dir, *, include_uploads=False, encrypt_password='',
                  keep_days=0, db_config=None, pg_dump_path=None,
                  base_dir=None, now=None):
    """执行一次备份，返回生成文件路径；失败抛 BackupError。"""
    base_dir = base_dir or os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    db_config = db_config or _default_db_config()
    os.makedirs(backup_dir, exist_ok=True)
    now = now or datetime.datetime.now()
    stamp = now.strftime('%Y%m%d_%H%M%S')
    work = tempfile.mkdtemp(prefix='itstudy_sched_backup_')
    try:
        dump_path = os.path.join(work, 'backup.sql')
        run_pg_dump(dump_path, db_config, pg_dump_path=pg_dump_path)
        zip_path = os.path.join(backup_dir, f'{_ZIP_PREFIX}{stamp}.zip')
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED,
                             allowZip64=True) as zf:
            zf.write(dump_path, 'backup.sql')
            info = [
                f'Backup time: {now.strftime("%Y-%m-%d %H:%M:%S")}',
                f'Database: {db_config["name"]}',
                f'Host: {db_config["host"]}:{db_config["port"]}',
                f'Include uploads: {"yes" if include_uploads else "no"}',
            ]
            if include_uploads:
                uploads_root = os.path.join(base_dir, 'static', 'uploads')
                if os.path.isdir(uploads_root):
                    for root, _dirs, files in os.walk(uploads_root):
                        for name in files:
                            full = os.path.join(root, name)
                            rel = os.path.relpath(full, uploads_root)
                            try:
                                zf.write(full, os.path.join('uploads', rel))
                            except OSError:
                                continue
                info.append('Uploads directory: static/uploads')
            listing = []
            for rel_dir in _LOG_DIRS:
                if rel_dir == 'static/uploads' and include_uploads:
                    continue
                dp = os.path.join(base_dir, rel_dir)
                if os.path.isdir(dp):
                    for root, _dirs, files in os.walk(dp):
                        for name in files:
                            listing.append(os.path.relpath(
                                os.path.join(root, name), base_dir).replace('\\', '/'))
            info.append('File listing:\n' + '\n'.join(sorted(listing)))
            zf.writestr('backup_info.txt', '\n'.join(info) + '\n')
        final_path = zip_path
        password = (encrypt_password or '').strip()
        if password:
            if len(password) < 8:
                raise BackupError('备份加密口令至少 8 位')
            from app.services.backup_crypto import encrypt_file
            enc_path = zip_path + '.enc'
            encrypt_file(zip_path, enc_path, password)
            try:
                os.remove(zip_path)
            except OSError:
                pass
            final_path = enc_path
        if keep_days and keep_days > 0:
            cleanup_old_backups(backup_dir, keep_days, now=now)
        return final_path
    finally:
        shutil.rmtree(work, ignore_errors=True)


def cleanup_old_backups(backup_dir, keep_days, now=None):
    """按修改时间清理超过 keep_days 天的定时备份文件，返回删除数量。"""
    now_ts = (now or datetime.datetime.now()).timestamp()
    cutoff = now_ts - keep_days * 86400
    removed = 0
    try:
        names = os.listdir(backup_dir)
    except OSError:
        return 0
    for name in names:
        if not name.startswith(_ZIP_PREFIX):
            continue
        if not (name.endswith('.zip') or name.endswith('.zip.enc')):
            continue
        path = os.path.join(backup_dir, name)
        try:
            if os.path.isfile(path) and os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            continue
    return removed
