# -*- coding: utf-8 -*-
"""安全遗留收尾回归（2026-12-16）：CSP nonce/哈希、插件 sandbox、备份加密。"""
import base64
import hashlib
import json
import os
import subprocess
import sys
import types
import zipfile

import pytest

from app import create_app

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSRF = 'secrem-csrf'
SQL_BYTES = b'-- dump\nCREATE TABLE t (x text);\n'


@pytest.fixture(scope='module')
def app(tmp_path_factory):
    """用临时最小插件目录替代本地 ignored 的 Introduction/，保证纯源码环境可测。"""
    root = tmp_path_factory.mktemp('sandbox_plugins')
    plugin_dir = root / 'Introduction-Chemistry'
    plugin_dir.mkdir()
    (plugin_dir / 'plugin.json').write_text(json.dumps({
        'id': 'chemistry', 'builtin_key': 'chem_intro', 'title': '初识化学',
        'subject': '化学', 'icon': 'fa-flask-vial',
        'url_prefix': '/chem-intro/', 'order': 20, 'entry': 'index.html',
    }, ensure_ascii=False), encoding='utf-8')
    (plugin_dir / 'index.html').write_text(
        '<!doctype html><html><head><title>初识化学</title></head>'
        '<body><h1>沙箱插件演示</h1></body></html>', encoding='utf-8')
    old = os.environ.get('ITSTUDY_INTRO_PLUGINS_DIR')
    os.environ['ITSTUDY_INTRO_PLUGINS_DIR'] = str(root)
    try:
        return create_app()
    finally:
        if old is None:
            os.environ.pop('ITSTUDY_INTRO_PLUGINS_DIR', None)
        else:
            os.environ['ITSTUDY_INTRO_PLUGINS_DIR'] = old


def _hash(value):
    return "'sha256-" + base64.b64encode(
        hashlib.sha256(value.encode('utf-8')).digest()).decode('ascii') + "'"


def _client(app, **sess):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return c


def test_prepare_html_injects_nonce_and_attr_hashes():
    from app.services.csp import prepare_html
    html = (
        '<html><head><style>.a{color:red}</style>'
        '<script>window.inline=1;</script>'
        '<script src="/static/a.js"></script></head>'
        '<body onload="init()" style="color: blue">'
        "<button onclick=\"go('x')\" style='margin:0'>ok</button>"
        '</body></html>')
    out, nonce, handlers, styles = prepare_html(html)
    assert f'<script nonce="{nonce}">' in out
    assert f'<style nonce="{nonce}">' in out
    assert '<script src="/static/a.js">' in out
    assert _hash('init()') in handlers
    assert _hash("go('x')") in handlers
    assert _hash('color: blue') in styles
    assert _hash('margin:0') in styles


def test_dynamic_pages_use_nonce_csp_without_unsafe_inline(app):
    client = app.test_client()
    resp = client.get('/admin/login')
    policy = resp.headers['Content-Security-Policy']
    # script-src/style-src 保持严格；style-src-attr 'unsafe-inline' 为有意
    # 放宽（JS innerHTML 动态样式，仅影响外观，见 app/__init__.py）
    script_src = policy.split('script-src ', 1)[1].split(';', 1)[0]
    style_src = policy.split('style-src ', 1)[1].split(';', 1)[0]
    assert "'unsafe-inline'" not in script_src
    assert "'unsafe-inline'" not in style_src
    assert "script-src 'self' 'nonce-" in policy
    assert "style-src 'self' 'nonce-" in policy
    assert 'script-src-attr' in policy and 'style-src-attr' in policy
    html = resp.get_data(as_text=True)
    token = policy.split("'nonce-", 1)[1].split("'", 1)[0]
    assert f'nonce="{token}"' in html
    # 第二次请求 nonce 轮换，不能复用
    policy2 = client.get('/admin/login').headers['Content-Security-Policy']
    token2 = policy2.split("'nonce-", 1)[1].split("'", 1)[0]
    assert token != token2
    # SPA 仍需 unsafe-eval（Vue 运行时编译），script-src/style-src 无 unsafe-inline
    spa = client.get('/app').headers['Content-Security-Policy']
    assert "'unsafe-eval'" in spa
    assert "'unsafe-inline'" not in spa.split('script-src ', 1)[1].split(';', 1)[0]
    assert "'unsafe-inline'" not in spa.split('style-src ', 1)[1].split(';', 1)[0]
    assert "'nonce-" in spa


def test_plugin_pages_sandboxed_with_cors_and_storage_shim(app):
    admin = _client(app, is_admin=True, admin_name='管理员')
    resp = admin.get('/chem-intro/')
    assert resp.status_code == 200
    policy = resp.headers['Content-Security-Policy']
    assert 'sandbox allow-scripts' in policy
    assert 'allow-top-navigation-by-user-activation' in policy
    # 插件页（第三方内容）必须走 CSP sandbox 隔离为 opaque origin：
    # opaque origin 下 CSP 的 'self' 不匹配任何 URL，故退化为 scheme 级
    # 源（含 'unsafe-inline'），安全边界是 sandbox 本身（opaque origin +
    # 无登录态），见 app/__init__.py 插件页 CSP 注释。
    assert 'default-src http: https: data: blob:' in policy
    assert resp.headers.get('Access-Control-Allow-Origin') == '*'
    html = resp.get_data(as_text=True)
    assert '__ITSTUDY_SANDBOX_SHIM__' in html


def test_backup_encryption_roundtrip_wrong_password_and_route(app, tmp_path, monkeypatch):
    from app.services.backup_crypto import MAGIC, decrypt_file, encrypt_file
    src = tmp_path / 'plain.zip'
    payload = (b'PK\x03\x04' + '备份内容'.encode('utf-8')) * 5000
    src.write_bytes(payload)
    enc = tmp_path / 'plain.zip.enc'
    encrypt_file(str(src), str(enc), 'Backup#Pass123')
    enc_bytes = enc.read_bytes()
    assert enc_bytes.startswith(MAGIC)
    assert payload not in enc_bytes
    out = tmp_path / 'out.zip'
    decrypt_file(str(enc), str(out), 'Backup#Pass123')
    assert out.read_bytes() == payload
    bad_out = tmp_path / 'bad.zip'
    with pytest.raises(Exception):
        decrypt_file(str(enc), str(bad_out), 'Wrong#Pass123')
    assert not bad_out.exists()

    # 管理端路由加密下载
    import app.blueprints.homework as hw
    real_subprocess_run = subprocess.run
    monkeypatch.setattr(hw.shutil, 'which', lambda name: r'C:\fake\pg_dump.exe')
    seen = {}

    def fake_run(argv, **kwargs):
        seen['called'] = True
        kwargs['stdout'].write(SQL_BYTES)
        return types.SimpleNamespace(returncode=0, stderr=b'')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    admin = _client(app, is_admin=True, admin_name='管理员')
    # 口令过短被拒绝且不执行 pg_dump
    resp = admin.post('/admin/backup/download', data={
        'csrf_token': CSRF, 'encrypt': '1', 'passphrase': '123'},
        headers={'X-CSRFToken': CSRF})
    assert resp.status_code in (302, 303)
    assert not seen
    resp = admin.post('/admin/backup/download', data={
        'csrf_token': CSRF, 'encrypt': '1', 'passphrase': 'Backup#Pass123'},
        headers={'X-CSRFToken': CSRF})
    assert resp.status_code == 200
    enc_data = resp.data
    assert enc_data.startswith(MAGIC)
    enc_file = tmp_path / 'route.zip.enc'
    enc_file.write_bytes(enc_data)
    zip_file = tmp_path / 'route.zip'
    decrypt_file(str(enc_file), str(zip_file), 'Backup#Pass123')
    zf = zipfile.ZipFile(str(zip_file))
    assert 'backup.sql' in zf.namelist()
    assert zf.read('backup.sql') == SQL_BYTES

    # 解密工具 CLI 可用
    cli_out = tmp_path / 'cli.zip'
    res = real_subprocess_run(
        [sys.executable, os.path.join(ROOT, 'tools', 'decrypt_backup.py'),
         str(enc_file), '-o', str(cli_out), '--password', 'Backup#Pass123'],
        capture_output=True, text=True, encoding='utf-8', timeout=60,
        env={**os.environ, 'PYTHONUTF8': '1'})
    assert res.returncode == 0, res.stdout + res.stderr
    assert zipfile.ZipFile(str(cli_out)).read('backup.sql') == SQL_BYTES
