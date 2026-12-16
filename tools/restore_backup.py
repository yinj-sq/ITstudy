# -*- coding: utf-8 -*-
"""数据库备份恢复工具 — 从管理端下载的备份 ZIP 恢复 PostgreSQL。

用法（在项目根目录、venv 激活状态下执行）:
    python tools/restore_backup.py backup_20261216_101500.zip
    python tools/restore_backup.py backup.zip --force   # 目标库非空时清空 public schema 后恢复

说明：
- 管理端「备份数据 → 下载备份 (ZIP)」中的 backup.sql 为 pg_dump 明文转储（UTF-8）；
- ZIP **仅包含数据库**，不含上传的课件/作业/提交等文件。文件需按 README
  「八、备份、升级与卸载」另行复制回 static\\uploads、static\\homework、
  static\\submissions、static\\question_img 与 instance\\secret_key；
- 默认要求目标库为空（public 下无表）。目标库非空时必须显式加 --force，
  会先执行 DROP SCHEMA public CASCADE; CREATE SCHEMA public; 再恢复（不可恢复，
  请先在管理端备份当前库）；
- 连接参数读取顺序与环境变量/项目一致：DB_HOST/DB_PORT/DB_USER/DB_PASS/DB_NAME，
  未设置时回落到 postgresql.txt 与内置默认（localhost:5432 / postgres / itstudy）。
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_db_config():
    """读取数据库连接参数（环境变量优先；否则读项目根 postgresql.txt）。"""
    cfg = {
        'host': os.environ.get('DB_HOST', ''),
        'port': os.environ.get('DB_PORT', ''),
        'user': os.environ.get('DB_USER', ''),
        'password': os.environ.get('DB_PASS', ''),
        'dbname': os.environ.get('DB_NAME', ''),
    }
    txt = os.path.join(BASE_DIR, 'postgresql.txt')
    if os.path.isfile(txt):
        parsed = {}
        try:
            with open(txt, encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if '=' in line:
                        k, v = line.split('=', 1)
                        parsed[k.strip()] = v.strip()
        except OSError:
            parsed = {}
        if not cfg['host']:
            cfg['host'] = parsed.get('host', '')
        if not cfg['port']:
            cfg['port'] = parsed.get('port', '')
        if not cfg['user']:
            cfg['user'] = parsed.get('user', '')
        if not cfg['password']:
            cfg['password'] = parsed.get('password', '')
        if not cfg['dbname']:
            cfg['dbname'] = parsed.get('dbname', '')
    cfg['host'] = cfg['host'] or 'localhost'
    cfg['port'] = cfg['port'] or '5432'
    cfg['user'] = cfg['user'] or 'postgres'
    cfg['password'] = cfg['password'] or '@@'
    cfg['dbname'] = cfg['dbname'] or 'itstudy'
    return cfg


def _run_psql(psql, cfg, args, sql_file=None):
    cmd = [psql, '-h', cfg['host'], '-p', str(cfg['port']),
           '-U', cfg['user'], '-d', cfg['dbname'], '-v', 'ON_ERROR_STOP=1']
    if sql_file:
        cmd += ['-f', sql_file]
    else:
        cmd += list(args)
    env = {**os.environ, 'PGPASSWORD': cfg['password'],
           'PGCLIENTENCODING': 'UTF8'}
    return subprocess.run(cmd, env=env, capture_output=True)


def _public_table_count(psql, cfg):
    proc = _run_psql(psql, cfg, [
        '-tAc',
        "SELECT count(*) FROM information_schema.tables "
        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'",
    ])
    if proc.returncode != 0:
        raise RuntimeError(
            '连接数据库失败: '
            + (proc.stderr or b'').decode('utf-8', 'replace')[:500])
    try:
        return int((proc.stdout or b'').decode('utf-8', 'replace').strip())
    except ValueError:
        return 0


def restore_backup(zip_path, force=False):
    """从备份 ZIP 恢复数据库。返回 (ok, message)。"""
    if not os.path.isfile(zip_path):
        return False, f'备份文件不存在：{zip_path}'
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            if 'backup.sql' not in names:
                return False, 'ZIP 中缺少 backup.sql，不是有效的 ITstudy 数据库备份'
            sql_bytes = zf.read('backup.sql')
    except (zipfile.BadZipFile, OSError) as exc:
        return False, f'无法读取备份文件：{exc}'

    psql = shutil.which('psql')
    if not psql:
        return False, '未找到 psql（PostgreSQL 客户端工具），请把 PostgreSQL 的 bin 目录加入 PATH'
    cfg = _load_db_config()

    try:
        existing = _public_table_count(psql, cfg)
    except RuntimeError as exc:
        return False, str(exc)

    if existing > 0:
        if not force:
            return False, (
                f'目标库 {cfg["dbname"]} 的 public schema 已有 {existing} 张表。'
                '恢复会与现有数据冲突：请先备份并新建空库/清空目标库，'
                '或确认已在管理端备份当前库后加 --force 清空 public schema 再恢复。')
        proc = _run_psql(psql, cfg, [
            '-c', 'DROP SCHEMA public CASCADE; CREATE SCHEMA public;'])
        if proc.returncode != 0:
            err = (proc.stderr or b'').decode('utf-8', 'replace')[:500]
            return False, f'清空目标库失败：{err}'

    fd, sql_path = tempfile.mkstemp(prefix='itstudy_restore_', suffix='.sql')
    os.close(fd)
    try:
        with open(sql_path, 'wb') as f:
            f.write(sql_bytes)
        proc = _run_psql(psql, cfg, [], sql_file=sql_path)
    finally:
        try:
            os.remove(sql_path)
        except OSError:
            pass
    if proc.returncode != 0:
        err = (proc.stderr or b'').decode('utf-8', 'replace')[:800]
        return False, f'恢复失败（psql 退出码 {proc.returncode}）：{err}'
    return True, (
        f'数据库 {cfg["dbname"]} 已从 {os.path.basename(zip_path)} 恢复。\n'
        '提醒：备份 ZIP 仅含数据库。上传的课件/作业/提交/题目图片等文件请按 README '
        '另行复制回 static\\uploads、static\\homework、static\\submissions、'
        'static\\question_img（以及 instance\\secret_key）。\n'
        '恢复完成后请重启 ITstudy 服务。')


def main(argv=None):
    parser = argparse.ArgumentParser(description='从备份 ZIP 恢复 ITstudy 数据库')
    parser.add_argument('zip_path', help='管理端下载的 backup_*.zip 路径')
    parser.add_argument('--force', action='store_true',
                        help='目标库非空时清空 public schema 后恢复（不可恢复，谨慎使用）')
    args = parser.parse_args(argv)
    ok, message = restore_backup(args.zip_path, force=args.force)
    stream = sys.stdout if ok else sys.stderr
    print(message, file=stream)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
