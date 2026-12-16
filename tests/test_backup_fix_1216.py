# -*- coding: utf-8 -*-
"""管理端数据库备份下载回归（2026-12-16）。

- pg_dump 以二进制流写入临时文件（不做 text=True 的 locale 解码），中文
  UTF-8 内容原样进入 ZIP 的 backup.sql，不因 cp936 解码报错/乱码；
- 超时上限提升到 600s 并返回 504；失败返回 500；
- 中间转储临时文件在成功/失败后都会被清理。
"""
import io
import os
import subprocess
import types
import zipfile

import pytest

from app import create_app
from app.extensions import db

CSRF = 'backup-fix-csrf'
SQL_BYTES = (
    '-- PostgreSQL database dump\n'
    'CREATE TABLE student (name text);\n'
    "INSERT INTO student VALUES ('张三'), ('李四');\n"
).encode('utf-8')


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _admin(app):
    client = app.test_client()
    with client.session_transaction() as s:
        s['is_admin'] = True
        s['admin_name'] = '管理员'
        s['csrf_token'] = CSRF
    return client


def _post(client):
    return client.post('/admin/backup/download',
                       data={'csrf_token': CSRF},
                       headers={'X-CSRFToken': CSRF})


def test_backup_streams_binary_utf8_and_cleans_temp(app, monkeypatch):
    import app.blueprints.homework as hw
    monkeypatch.setattr(hw.shutil, 'which', lambda name: r'C:\fake\pg_dump.exe')
    seen = {}
    created_tmp = []

    def fake_run(argv, **kwargs):
        seen['argv'] = argv
        seen['timeout'] = kwargs.get('timeout')
        seen['env'] = kwargs.get('env')
        out = kwargs.get('stdout')
        assert out is not None and hasattr(out, 'write'), '必须流式写入 stdout 文件'
        assert kwargs.get('text') in (None, False), '不得使用文本模式解码输出'
        seen['tmp_name'] = out.name
        created_tmp.append(out.name)
        out.write(SQL_BYTES)
        return types.SimpleNamespace(returncode=0, stderr=b'')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    resp = _post(_admin(app))
    assert resp.status_code == 200, resp.get_data(as_text=True)[:200]
    assert 'zip' in (resp.headers.get('Content-Type') or '')
    zf = zipfile.ZipFile(io.BytesIO(resp.data))
    names = set(zf.namelist())
    assert 'backup.sql' in names and 'backup_info.txt' in names
    assert zf.read('backup.sql') == SQL_BYTES, '中文 UTF-8 SQL 转储必须原样保留'
    info = zf.read('backup_info.txt').decode('utf-8')
    assert 'File listing:' in info
    assert seen['timeout'] == 600
    assert seen['env'].get('PGCLIENTENCODING') == 'UTF8'
    assert seen['argv'][0] == r'C:\fake\pg_dump.exe'
    assert created_tmp and not os.path.exists(created_tmp[0]), '转储临时文件未清理'


def test_backup_timeout_returns_504(app, monkeypatch):
    import app.blueprints.homework as hw
    monkeypatch.setattr(hw.shutil, 'which', lambda name: r'C:\fake\pg_dump.exe')

    def fake_run(argv, **kwargs):
        raise subprocess.TimeoutExpired(cmd=argv, timeout=kwargs.get('timeout'))

    monkeypatch.setattr(subprocess, 'run', fake_run)
    resp = _post(_admin(app))
    assert resp.status_code == 504


def test_backup_failure_returns_500(app, monkeypatch):
    import app.blueprints.homework as hw
    monkeypatch.setattr(hw.shutil, 'which', lambda name: r'C:\fake\pg_dump.exe')

    def fake_run(argv, **kwargs):
        return types.SimpleNamespace(returncode=1, stderr=b'pg_dump: error')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    resp = _post(_admin(app))
    assert resp.status_code == 500


def test_backup_page_clarifies_db_only():
    tpl = open('templates/admin_backup.html', encoding='utf-8').read()
    assert '不含上传文件' in tpl
    assert 'static\\uploads' in tpl
