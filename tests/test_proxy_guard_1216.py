# -*- coding: utf-8 -*-
"""可信代理失配时 is_local() fail-closed 回归 + 样例配置密钥清理（2026-12-16）。

场景：TRUST_PROXY_HEADERS=1 且配置了 PROXY_SECRET，但同机 Nginx 注入的
X-Proxy-Secret 缺失/不一致 → 应用不采信转发头，remote_addr 回落到
127.0.0.1。此前 is_local() 只看 remote_addr，把外部经代理来的请求误判为
“本机”，使「管理员远程登录已关闭」开关被旁路。修复后：带转发头且未通过
密钥门的请求一律按非本机处理；真正直连本机（无转发头）仍视为本机。
"""
from pathlib import Path

import pytest

from app import create_app
from app.extensions import db
from app.models import SystemConfig

_ROOT = Path(__file__).resolve().parents[1]
LEAKED_SECRET = '09JxEWs92pIV_6we8SHAwMKZk-TZapG-tzB7qm_IQxo'


@pytest.fixture
def proxy_app(monkeypatch):
    from app import config as _config
    monkeypatch.setattr(_config.Config, 'TRUST_PROXY_HEADERS', True)
    monkeypatch.setattr(_config.Config, 'PROXY_SECRET', 'guard-1216-secret')
    return create_app()


def _set_remote_off(app):
    with app.app_context():
        old = SystemConfig.get('admin_remote_enabled')
        SystemConfig.set('admin_remote_enabled', 'false')
        db.session.commit()
        SystemConfig._invalidate_cache()
        return old


def _restore_remote_off(app, old):
    with app.app_context():
        SystemConfig.set('admin_remote_enabled', old if old is not None else 'true')
        db.session.commit()
        SystemConfig._invalidate_cache()


def test_untrusted_proxy_from_loopback_treated_as_remote(proxy_app):
    """密钥缺失/错误 + 同机代理转发头 + remote=127.0.0.1 → 不算本机。"""
    app = proxy_app
    old = _set_remote_off(app)
    try:
        client = app.test_client()
        base = {'REMOTE_ADDR': '127.0.0.1'}

        # 缺少 X-Proxy-Secret：不采信转发头，但仍能看出经过代理 → 拒绝
        resp = client.get('/admin/login', environ_base=base,
                          headers={'X-Forwarded-For': '203.0.113.9'})
        assert resp.status_code == 403, '未通过密钥门的代理请求不应判为本机'

        # 密钥错误（Nginx 与应用配置不一致的真实故障形态）：同样拒绝
        resp = client.get('/admin/login', environ_base=base,
                          headers={'X-Forwarded-For': '203.0.113.9',
                                   'X-Proxy-Secret': 'wrong-secret'})
        assert resp.status_code == 403

        # JSON 接口同样拒绝（管理端保持"仅本机"口径）
        resp = client.post('/api/auth/admin-login', environ_base=base,
                           headers={'X-Forwarded-For': '203.0.113.9',
                                    'X-Proxy-Secret': 'wrong-secret'},
                           json={'username': 'x', 'password': 'y'})
        assert resp.status_code == 403
        assert '管理员远程登录已关闭' in (resp.get_json() or {}).get('message', '')

        # 携带正确密钥：ProxyFix 生效，remote 为公网地址 → 仍按非本机拒绝
        resp = client.get('/admin/login', environ_base=base,
                          headers={'X-Forwarded-For': '203.0.113.9',
                                   'X-Proxy-Secret': 'guard-1216-secret'})
        assert resp.status_code == 403

        # 对照：真正直连本机（无任何转发头）仍允许进入管理员登录页
        resp = client.get('/admin/login', environ_base=base)
        assert resp.status_code == 200
    finally:
        _restore_remote_off(app, old)


def test_nginx_sample_has_no_leaked_secret():
    conf = (_ROOT / 'docs' / 'itstudy.conf').read_text(encoding='utf-8')
    assert LEAKED_SECRET not in conf, '样例配置不得包含真实代理密钥'
    assert 'REPLACE_WITH_RANDOM_PROXY_SECRET' in conf
    assert '172.19.21.36' not in conf, '样例不得残留作者实机 IP'


def test_tech_reference_documents_proxy_secret():
    doc = (_ROOT / 'docs' / '技术参考.md').read_text(encoding='utf-8')
    assert 'proxy_secret' in doc
    assert 'X-Proxy-Secret' in doc
