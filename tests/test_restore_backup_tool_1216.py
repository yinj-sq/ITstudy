# -*- coding: utf-8 -*-
"""数据库备份恢复工具回归（2026-12-16）。"""
import importlib.util
import os
import types
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_tool():
    path = os.path.join(ROOT, 'tools', 'restore_backup.py')
    spec = importlib.util.spec_from_file_location('restore_backup_tool', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_zip(tmp_path, sql_bytes=b'CREATE TABLE demo(id int);\n'):
    p = tmp_path / 'backup_20261216.zip'
    with zipfile.ZipFile(p, 'w') as zf:
        zf.writestr('backup.sql', sql_bytes)
        zf.writestr('backup_info.txt', 'Backup time: ...\n')
    return p


def test_restore_requires_valid_zip(tmp_path):
    mod = _load_tool()
    ok, msg = mod.restore_backup(str(tmp_path / 'missing.zip'))
    assert ok is False and '不存在' in msg
    bad = tmp_path / 'bad.zip'
    with zipfile.ZipFile(bad, 'w') as zf:
        zf.writestr('other.txt', 'x')
    ok, msg = mod.restore_backup(str(bad))
    assert ok is False and 'backup.sql' in msg


def test_restore_into_empty_db_runs_psql_with_utf8(tmp_path, monkeypatch):
    mod = _load_tool()
    z = _make_zip(tmp_path, sql_bytes="INSERT INTO student VALUES ('张三');\n".encode('utf-8'))
    calls = []

    def fake_run(cmd, env=None, capture_output=None):
        calls.append({'cmd': cmd, 'env': env})
        if '-tAc' in cmd:
            return types.SimpleNamespace(returncode=0, stdout=b'0\n', stderr=b'')
        # 验证恢复时 SQL 文件已落盘且内容完整
        sql_path = cmd[cmd.index('-f') + 1]
        assert os.path.isfile(sql_path)
        assert open(sql_path, 'rb').read() == "INSERT INTO student VALUES ('张三');\n".encode('utf-8')
        return types.SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

    monkeypatch.setattr(mod.shutil, 'which', lambda name: r'C:\pg\psql.exe')
    monkeypatch.setattr(mod.subprocess, 'run', fake_run)
    ok, msg = mod.restore_backup(str(z))
    assert ok is True and '已从' in msg
    assert '仅含数据库' in msg
    assert len(calls) == 2
    assert calls[1]['env']['PGCLIENTENCODING'] == 'UTF8'
    # 临时 SQL 文件已清理
    assert not os.path.exists(calls[1]['cmd'][calls[1]['cmd'].index('-f') + 1])


def test_restore_refuses_non_empty_db_unless_force(tmp_path, monkeypatch):
    mod = _load_tool()
    z = _make_zip(tmp_path)
    calls = []

    def fake_run(cmd, env=None, capture_output=None):
        calls.append(cmd)
        if '-tAc' in cmd:
            return types.SimpleNamespace(returncode=0, stdout=b'5\n', stderr=b'')
        return types.SimpleNamespace(returncode=0, stdout=b'', stderr=b'')

    monkeypatch.setattr(mod.shutil, 'which', lambda name: r'C:\pg\psql.exe')
    monkeypatch.setattr(mod.subprocess, 'run', fake_run)
    ok, msg = mod.restore_backup(str(z))
    assert ok is False and '已有 5 张表' in msg and '--force' in msg
    assert len(calls) == 1  # 仅做了表数量检查，未执行恢复

    calls.clear()
    ok, msg = mod.restore_backup(str(z), force=True)
    assert ok is True
    assert any('DROP SCHEMA public CASCADE' in c for c in calls[0]) or \
        any('DROP SCHEMA public CASCADE' in ' '.join(call) for call in calls)
    assert len(calls) == 3  # 检查 + 清空 + 恢复


def test_restore_reports_psql_failure(tmp_path, monkeypatch):
    mod = _load_tool()
    z = _make_zip(tmp_path)

    def fake_run(cmd, env=None, capture_output=None):
        if '-tAc' in cmd:
            return types.SimpleNamespace(returncode=0, stdout=b'0\n', stderr=b'')
        return types.SimpleNamespace(returncode=3, stdout=b'',
                                     stderr='语法错误'.encode('utf-8'))

    monkeypatch.setattr(mod.shutil, 'which', lambda name: r'C:\pg\psql.exe')
    monkeypatch.setattr(mod.subprocess, 'run', fake_run)
    ok, msg = mod.restore_backup(str(z))
    assert ok is False and '恢复失败' in msg and '语法错误' in msg
