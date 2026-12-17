# -*- coding: utf-8 -*-
"""Introduction 学习资源插件：启动扫描、自动导航、注入与地理地图适配。"""
import json
import os
import uuid

import pytest

from app import create_app
from app.extensions import cache, db
from app.models import (Class, Resource, Student, Subject, Teacher,
                        resource_audience, teacher_subject)
from app.services.intro_plugins import (discover_intro_plugins,
                                        get_intro_plugins)

CSRF = 'intro-plugins-csrf'

_MANIFESTS = {
    'Introduction-Physics': {
        'id': 'physics', 'builtin_key': 'physics_intro', 'title': '初识物理',
        'subject': '物理', 'icon': 'fa-atom', 'url_prefix': '/physics-intro/',
        'order': 10, 'entry': 'index.html',
    },
    'Introduction-Chemistry': {
        'id': 'chemistry', 'builtin_key': 'chem_intro', 'title': '初识化学',
        'subject': '化学', 'icon': 'fa-flask-vial', 'url_prefix': '/chem-intro/',
        'order': 20, 'entry': 'index.html',
    },
    'Introduction-Biology': {
        'id': 'biology', 'builtin_key': 'biology_intro', 'title': '初识生物',
        'subject': '生物', 'icon': 'fa-dna', 'url_prefix': '/bio-intro/',
        'order': 30, 'entry': 'index.html',
    },
    'Introduction-Geography': {
        'id': 'geography', 'builtin_key': 'geography_intro',
        'title': '初识地理', 'subject': '地理', 'icon': 'fa-earth-asia',
        'url_prefix': '/geo-intro/', 'order': 40, 'entry': 'index.html',
        'path_prefix_rewrites': [
            {'from': '/content/map/', 'to': '{prefix}content/map/'}],
        'spa_fallbacks': [
            {'prefix': 'content/map/', 'shell': 'content/map/app.html'}],
        'tiles': {
            'path_prefix': 'content/map/__tiles/',
            'cache_dir': 'content/map/__tiles',
            'allowed_hosts': ['openstreetmap.org'],
        },
    },
}


def _write_plugin(root, folder, manifest):
    directory = root / folder
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'plugin.json').write_text(
        json.dumps(manifest, ensure_ascii=False), encoding='utf-8')
    (directory / 'index.html').write_text(
        f'<!doctype html><html><head><title>{manifest["title"]}</title></head>'
        f'<body><h1>{manifest["title"]}</h1>'
        f'<script>window.pageInlineScript=1;</script></body></html>',
        encoding='utf-8')
    return directory


def _write_all(root):
    for folder, manifest in _MANIFESTS.items():
        directory = _write_plugin(root, folder, manifest)
        (directory / 'assets').mkdir(exist_ok=True)
        (directory / 'assets' / 'app.js').write_text(
            '// plugin asset\n', encoding='utf-8')
        if manifest['id'] == 'geography':
            map_dir = directory / 'content' / 'map'
            (map_dir / '_nuxt').mkdir(parents=True, exist_ok=True)
            (map_dir / '__tiles').mkdir(parents=True, exist_ok=True)
            (map_dir / 'app.html').write_text(
                '<!doctype html><html><head>'
                '<link rel="stylesheet" href="/content/map/_nuxt/a.css">'
                '<script type="module" src="/content/map/_nuxt/x.js"></script>'
                '</head><body><div id="map-app">map</div></body></html>',
                encoding='utf-8')
            (map_dir / 'index.html').write_text(
                '<!doctype html><title>地图</title><body>index</body>',
                encoding='utf-8')
            (map_dir / '_nuxt' / 'x.js').write_text(
                'fetch("/content/map/__local_api/index.json");',
                encoding='utf-8')
            (map_dir / '__tiles' / 'abcdef01.png').write_bytes(
                b'\x89PNG\r\n\x1a\nCACHED-TILE')


@pytest.fixture(scope='module')
def app(tmp_path_factory):
    root = tmp_path_factory.mktemp('intro_plugins_all')
    _write_all(root)
    old = os.environ.get('ITSTUDY_INTRO_PLUGINS_DIR')
    os.environ['ITSTUDY_INTRO_PLUGINS_DIR'] = str(root)
    try:
        return create_app()
    finally:
        if old is None:
            os.environ.pop('ITSTUDY_INTRO_PLUGINS_DIR', None)
        else:
            os.environ['ITSTUDY_INTRO_PLUGINS_DIR'] = old


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _client(app, **sess):
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return client


def _resource(key):
    return Resource.query.filter_by(builtin_key=key).order_by(
        Resource.id).first()


def test_discover_plugins_ignores_invalid_dirs(tmp_path):
    _write_plugin(tmp_path, 'Good', {
        'id': 'good', 'builtin_key': 'good_intro', 'title': '好',
        'subject': '物理', 'url_prefix': '/good-intro/', 'order': 5})
    (tmp_path / 'NoManifest').mkdir()
    bad = tmp_path / 'BadManifest'
    bad.mkdir()
    (bad / 'plugin.json').write_text('{not json', encoding='utf-8')
    no_entry = tmp_path / 'NoEntry'
    no_entry.mkdir()
    (no_entry / 'plugin.json').write_text(json.dumps({
        'id': 'noentry', 'builtin_key': 'noentry_intro', 'title': '缺入口',
        'subject': '物理', 'url_prefix': '/noentry-intro/',
        'entry': 'missing.html'}), encoding='utf-8')
    plugins = discover_intro_plugins(str(tmp_path))
    assert [p.id for p in plugins] == ['good']
    assert discover_intro_plugins(str(tmp_path / 'missing')) == []


def test_startup_seeds_all_detected_plugins(app):
    with app.app_context():
        plugins = get_intro_plugins()
        assert [p.id for p in plugins] == [
            'physics', 'chemistry', 'biology', 'geography']
        expected = {
            'physics_intro': ('初识物理', '/physics-intro/', '物理', 'fa-atom'),
            'chem_intro': ('初识化学', '/chem-intro/', '化学', 'fa-flask-vial'),
            'biology_intro': ('初识生物', '/bio-intro/', '生物', 'fa-dna'),
            'geography_intro': ('初识地理', '/geo-intro/', '地理',
                                'fa-earth-asia'),
        }
        for key, (title, url, subject, _icon) in expected.items():
            res = _resource(key)
            assert res is not None and res.is_builtin is True
            assert res.title == title
            assert res.url == url
            assert res.subject is not None and res.subject.name == subject


def test_admin_study_nav_lists_all_plugins(app):
    admin = _client(app, is_admin=True)
    html = admin.get('/study').get_data(as_text=True)
    for plugin in _MANIFESTS.values():
        assert plugin['title'] in html
        assert f'href="{plugin["url_prefix"]}"' in html
    # 硬编码的旧「初识化学」顶部导航条目已移除
    base = admin.get('/admin/dashboard').get_data(as_text=True)
    assert '/chem-intro/' not in base


def test_unauthorized_users_do_not_see_nav_and_are_denied(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        subj = Subject(name=f'__ip_other_{sfx}', sort_order=990)
        db.session.add(subj)
        db.session.flush()
        teacher = Teacher(username=f'__ip_t_{sfx}', display_name='无授权教师',
                          grade='高一')
        teacher.set_password('pass123456')
        db.session.add(teacher)
        db.session.flush()
        db.session.execute(teacher_subject.insert().values(
            teacher_id=teacher.id, subject_id=subj.id))
        cls = Class(name=f'__ip_c_{sfx}')
        db.session.add(cls)
        db.session.flush()
        student = Student(name='无授权学生', student_number=f'__ip_s_{sfx}',
                          student_class=cls.name, class_id=cls.id,
                          has_changed_password=True)
        student.set_password('pass123456')
        db.session.add(student)
        db.session.commit()
        ids = (teacher.id, subj.id, cls.id, student.id)
    try:
        teacher_client = _client(app, is_teacher=True, teacher_id=ids[0],
                                 teacher_name='无授权教师', teacher_mode='edit')
        assert teacher_client.get('/physics-intro/').status_code == 403
        study = teacher_client.get('/study?mode=classroom').get_data(as_text=True)
        assert 'href="/physics-intro/"' not in study
        student_client = _client(app, student_id=ids[3],
                                 student_name='无授权学生')
        assert student_client.get('/physics-intro/').status_code == 403
        assert 'href="/physics-intro/"' not in student_client.get(
            '/study').get_data(as_text=True)
    finally:
        with app.app_context():
            db.session.execute(teacher_subject.delete().where(
                teacher_subject.c.teacher_id == ids[0]))
            Student.query.filter_by(id=ids[3]).delete(synchronize_session=False)
            Teacher.query.filter_by(id=ids[0]).delete(synchronize_session=False)
            Class.query.filter_by(id=ids[2]).delete(synchronize_session=False)
            Subject.query.filter_by(id=ids[1]).delete(synchronize_session=False)
            db.session.commit()
            cache.clear()


def test_authorized_teacher_sees_plugin_nav_and_can_open(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        plugin = next(p for p in get_intro_plugins() if p.id == 'physics')
        res = _resource(plugin.builtin_key)
        assert res is not None
        db.session.execute(resource_audience.delete().where(
            resource_audience.c.resource_id == res.id))
        subj = Subject(name=f'__ip_phys_{sfx}', sort_order=991)
        db.session.add(subj)
        db.session.flush()
        teacher = Teacher(username=f'__ip_tp_{sfx}', display_name='物理教师',
                          grade='高一')
        teacher.set_password('pass123456')
        db.session.add(teacher)
        db.session.flush()
        db.session.execute(teacher_subject.insert().values(
            teacher_id=teacher.id, subject_id=subj.id))
        db.session.execute(resource_audience.insert().values(
            resource_id=res.id, grade=None, subject_id=subj.id))
        db.session.commit()
        from app.blueprints.resources import _invalidate_audience_caches
        _invalidate_audience_caches()
        ids = (teacher.id, subj.id, res.id)
    try:
        teacher_client = _client(app, is_teacher=True, teacher_id=ids[0],
                                 teacher_name='物理教师', teacher_mode='edit')
        study = teacher_client.get('/study').get_data(as_text=True)
        assert 'href="/physics-intro/"' in study
        assert '初识物理' in study
        assert 'href="/chem-intro/"' not in study
        assert 'href="/geo-intro/"' not in study
        assert teacher_client.get('/physics-intro/').status_code == 200
        lesson = teacher_client.get(f'/study/lesson/{ids[2]}')
        assert lesson.status_code == 302
        assert lesson.headers['Location'].endswith('/physics-intro/')
    finally:
        with app.app_context():
            db.session.execute(resource_audience.delete().where(
                resource_audience.c.resource_id == ids[2]))
            db.session.execute(teacher_subject.delete().where(
                teacher_subject.c.teacher_id == ids[0]))
            Teacher.query.filter_by(id=ids[0]).delete(synchronize_session=False)
            Subject.query.filter_by(id=ids[1]).delete(synchronize_session=False)
            db.session.commit()
            from app.blueprints.resources import _invalidate_audience_caches
            _invalidate_audience_caches()
            cache.clear()


def test_plugin_pages_get_ai_assistant_and_back_link(app):
    admin = _client(app, is_admin=True)
    for prefix, title in (('/physics-intro/', '初识物理'),
                          ('/bio-intro/', '初识生物')):
        resp = admin.get(prefix)
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert title in body
        assert '/static/js/intro-ai.js' in body
        assert 'id="introBack"' in body
        assert 'href="/"' in body
        assert 'ITSTUDY_COPYRIGHT' in body
        assert 'YINJUN' in body
        # AI 入口必须先于页面内联脚本执行（原生 fetch 需早于页面覆盖）
        assert 'intro-ai.js' in body[:body.index('window.pageInlineScript')]
        assert body.index('/static/js/intro-ai.js') < body.index('</head>')
        assert admin.get(prefix + 'assets/app.js').status_code == 200


def test_geography_map_prefix_rewrite_spa_and_tiles(app):
    admin = _client(app, is_admin=True)
    index = admin.get('/geo-intro/')
    assert index.status_code == 200
    assert '初识地理' in index.get_data(as_text=True)
    assert 'id="introBack"' in index.get_data(as_text=True)

    app_html = admin.get('/geo-intro/content/map/app.html')
    assert app_html.status_code == 200
    body = app_html.get_data(as_text=True)
    assert '/geo-intro/content/map/_nuxt/x.js' in body
    assert '/geo-intro/content/map/_nuxt/a.css' in body
    assert '"/content/map/' not in body
    assert 'id="introBack"' in body

    spa = admin.get('/geo-intro/content/map/map')
    assert spa.status_code == 200
    assert 'id="map-app"' in spa.get_data(as_text=True)
    assert '/geo-intro/content/map/_nuxt/x.js' in spa.get_data(as_text=True)

    js = admin.get('/geo-intro/content/map/_nuxt/x.js')
    assert js.status_code == 200
    assert '/geo-intro/content/map/__local_api/index.json' in js.get_data(
        as_text=True)
    assert 'application/javascript' in js.headers['Content-Type']

    cached = admin.get('/geo-intro/content/map/__tiles/abcdef01.png')
    assert cached.status_code == 200
    assert cached.data.startswith(b'\x89PNG')
    assert cached.data.endswith(b'CACHED-TILE')

    # 未缓存且模板主机不在白名单：返回占位图而非回源
    placeholder = admin.get(
        '/geo-intro/content/map/__tiles/1/2/3'
        '?u=https://evil.example/{z}/{x}/{y}.png')
    assert placeholder.status_code == 200
    assert placeholder.data.startswith(b'\x89PNG')
    assert not placeholder.data.endswith(b'CACHED-TILE')


def test_plugin_routes_anonymous_open_and_resist_traversal(app):
    # 匿名放行为有意设计（require_plugin_access）：插件页由 CSP sandbox
    # 隔离为 opaque origin，页内子资源不带会话 cookie——若对未登录请求
    # 302/403，子资源全部加载失败。插件内容是公开第三方教育内容；
    # 已登录用户仍按平台内授权规则校验（未授权 403）。
    anon = app.test_client()
    resp = anon.get('/physics-intro/')
    assert resp.status_code == 200
    policy = resp.headers.get('Content-Security-Policy', '')
    assert 'sandbox allow-scripts' in policy
    assert 'allow-top-navigation-by-user-activation' in policy
    admin = _client(app, is_admin=True)
    assert admin.get('/physics-intro/..%2Fplugin.json').status_code == 404
    assert admin.get('/physics-intro/%2e%2e%2fplugin.json').status_code == 404
    missing = admin.get('/physics-intro/no-such-file.html')
    assert missing.status_code == 404


def test_ai_chat_skips_page_chrome_and_uses_native_fetch():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    chat_js = open(os.path.join(root, 'static', 'js', 'ai-chat.js'),
                   encoding='utf-8').read()
    assert "PAGE_CHROME_SELECTOR" in chat_js
    assert "__ITSTUDY_NATIVE_FETCH__" in chat_js
    assert "document.querySelector('main')||document.querySelector('.container')" not in chat_js
    intro_js = open(os.path.join(root, 'static', 'js', 'intro-ai.js'),
                    encoding='utf-8').read()
    assert "__ITSTUDY_NATIVE_FETCH__" in intro_js
