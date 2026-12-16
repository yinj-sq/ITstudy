# -*- coding: utf-8 -*-
"""系统健康页与插件管理页回归（2026-12-16）。"""
import pytest

from app import create_app
from app.extensions import db

CSRF = 'health-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _client(app, **sess):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return c


def test_health_page_requires_admin_and_shows_metrics(app):
    admin = _client(app, is_admin=True, admin_name='管理员')
    resp = admin.get('/admin/health')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    for text in ('系统健康', '数据库', '磁盘空间', '在线概况', '运行参数',
                 '目录占用', 'static/uploads', 'logs', 'Introduction'):
        assert text in html, f'健康页缺少 {text}'
    # 学生/匿名不可访问管理端健康页
    stu = _client(app, student_id=1, student_name='学生')
    assert stu.get('/admin/health').status_code == 302
    assert _client(app).get('/admin/health').status_code == 302


def test_plugins_page_lists_loaded_and_dormant_plugins(app, monkeypatch):
    from app.services import intro_plugins as ip
    monkeypatch.setattr(ip, 'known_intro_plugins', lambda: {
        '__fake_geo': {'id': 'geo_fake', 'title': '测试休眠插件',
                       'subject': '地理', 'url_prefix': '/geo-fake/'},
    })
    admin = _client(app, is_admin=True, admin_name='管理员')
    resp = admin.get('/admin/plugins')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert '插件管理' in html
    assert 'plugin.json' in html
    assert '未安装（休眠）' in html
    assert '测试休眠插件' in html
    assert '内置资源批量授权' in html
    assert _client(app).get('/admin/plugins').status_code == 302


def test_admin_nav_has_health_and_plugins_links():
    base = open('templates/base.html', encoding='utf-8').read()
    assert 'href="/admin/health"' in base
    assert 'href="/admin/plugins"' in base
