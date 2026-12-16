# -*- coding: utf-8 -*-
"""可选定时备份：pg_dump 全库转储 + 可选上传文件 + 可选 AES-256-GCM 加密。

供 CLI（tools/scheduled_backup.py）与测试调用；不依赖 Flask 请求上下文。
include_uploads=True 打包 static/uploads、homework、submissions、question_img 四个目录。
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
_UPLOAD_DIRS = _LOG_DIRS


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


def _unique_target(backup_dir, stamp, suffix):
    """同一秒内多次备份也不覆盖已有文件。"""
    target = os.path.join(backup_dir, f'{_ZIP_PREFIX}{stamp}{suffix}')
    n = 1
    while os.path.exists(target):
        target = os.path.join(backup_dir, f'{_ZIP_PREFIX}{stamp}_{n}{suffix}')
        n += 1
    return target


def create_backup(backup_dir, *, include_uploads=False, encrypt_password='',
                  keep_days=0, db_config=None, pg_dump_path=None,
                  base_dir=None, now=None):
    """执行一次备份，返回生成文件路径；失败抛 BackupError。"""
    base_dir = base_dir or os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    db_config = db_config or _default_db_config()
    password = (encrypt_password or '').strip()
    # 先校验口令：避免跑完 pg_dump/写好明文 zip 后才因口令过短失败并残留明文备份
    if password and len(password) < 8:
        raise BackupError('备份加密口令至少 8 位')
    os.makedirs(backup_dir, exist_ok=True)
    now = now or datetime.datetime.now()
    stamp = now.strftime('%Y%m%d_%H%M%S')
    # 临时目录放在备份目录内（同文件系统）：成功后原子 os.replace 到最终文件名；
    # 任何失败都由 finally 清理，不会在 backup_dir 留下明文 zip / 半截 .enc
    work = tempfile.mkdtemp(prefix='.itstudy_backup_work_', dir=backup_dir)
    try:
        dump_path = os.path.join(work, 'backup.sql')
        run_pg_dump(dump_path, db_config, pg_dump_path=pg_dump_path)
        zip_local = os.path.join(work, 'backup.zip')
        with zipfile.ZipFile(zip_local, 'w', zipfile.ZIP_DEFLATED,
                             allowZip64=True) as zf:
            zf.write(dump_path, 'backup.sql')
            info = [
                f'Backup time: {now.strftime("%Y-%m-%d %H:%M:%S")}',
                f'Database: {db_config["name"]}',
                f'Host: {db_config["host"]}:{db_config["port"]}',
                f'Include uploads: {"yes" if include_uploads else "no"}',
            ]
            if include_uploads:
                for rel_dir in _UPLOAD_DIRS:
                    folder_name = rel_dir.split('/', 1)[1]
                    folder_root = os.path.join(base_dir, *rel_dir.split('/'))
                    if not os.path.isdir(folder_root):
                        continue
                    for root, _dirs, files in os.walk(folder_root):
                        for name in files:
                            full = os.path.join(root, name)
                            rel = os.path.relpath(full, folder_root)
                            try:
                                zf.write(full, os.path.join(folder_name, rel))
                            except OSError:
                                continue
                info.append('Included directories: ' + ', '.join(_UPLOAD_DIRS))
            listing = []
            for rel_dir in _LOG_DIRS:
                if include_uploads:
                    continue
                dp = os.path.join(base_dir, *rel_dir.split('/'))
                if os.path.isdir(dp):
                    for root, _dirs, files in os.walk(dp):
                        for name in files:
                            listing.append(os.path.relpath(
                                os.path.join(root, name), base_dir).replace('\\', '/'))
            info.append('File listing:\n' + '\n'.join(sorted(listing)))
            zf.writestr('backup_info.txt', '\n'.join(info) + '\n')
        if password:
            from app.services.backup_crypto import encrypt_file
            enc_local = os.path.join(work, 'backup.zip.enc')
            encrypt_file(zip_local, enc_local, password)
            src_local, suffix = enc_local, '.zip.enc'
        else:
            src_local, suffix = zip_local, '.zip'
        target = _unique_target(backup_dir, stamp, suffix)
        os.replace(src_local, target)
        if keep_days and keep_days > 0:
            cleanup_old_backups(backup_dir, keep_days, now=now)
        return target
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
