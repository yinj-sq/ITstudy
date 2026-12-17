# -*- coding: utf-8 -*-
"""初识化学内置子网站：种子、授权、课堂与 3D 单页前缀改写回归（2026-12-03）。

覆盖（通用插件引擎化后保留原行为口径）：
- 启动种子创建 ``builtin_key='chem_intro'`` 的内置资源与默认章节；
- 管理员可在内置资源批量授权页看到并按学科授权；
- 被授权教师在编辑/只读模式都能访问子站与 3D 单页；
- 未授权教师、未命中教师范围的学生被 403 拒绝；
- 学生课堂页/课堂舞台按班级跟随被授权教师；
- 3D 单页 HTML/React Router 在 /chem-intro 前缀下的响应期改写。
"""
import json
import os
import uuid

import pytest

from app import create_app
from app.blueprints.auth import TEACHER_READONLY_CODE_KEY
from app.extensions import cache, db
from app.models import (Class, ClassroomSession, Resource, Student, Subject,
                        SystemConfig, Teacher, resource_audience, teacher_class,
                        teacher_subject)
from app.services.intro_plugins import (
    ensure_intro_plugin_resource, plugin_for_builtin_key)
from app.utils import password_fingerprint

CSRF = 'chem-intro-csrf'
CHEM_INTRO_KEY = 'chem_intro'
CHEM_INTRO_URL = '/chem-intro/'

_MANIFEST = {
    'id': 'chemistry',
    'builtin_key': 'chem_intro',
    'title': '初识化学',
    'subject': '化学',
    'icon': 'fa-flask-vial',
    'url_prefix': '/chem-intro/',
    'order': 20,
    'entry': 'index.html',
    'root_aliases': [
        {'url_prefix': '/content/lab3d/', 'dir': 'content/lab3d/',
         'allow_html': False},
        {'url_prefix': '/assets/', 'dir': 'content/lab3d/assets/'},
        {'url_prefix': '/previews/', 'dir': 'content/lab3d/previews/'},
        {'url_prefix': '/geography/', 'dir': 'content/lab3d/geography/'},
    ],
    'spa_routes': {
        'exact': ['experiments', 'experiment', 'admin', 'account', 'privacy'],
        'prefixes': ['experiment/'],
        'entry': 'content/lab3d/index-offline.html',
    },
    'file_rewrites': [
        {'file': 'content/lab3d/index-offline.html',
         'old': "var marker = '/content/lab3d';",
         'new': "var marker = '{prefix_base}/content/lab3d';"},
        {'file': 'content/lab3d/index-offline.html',
         'old': "history.replaceState(null, '', target);",
         'new': "history.replaceState(null, '', '{prefix_base}' + target);"},
        {'file': 'content/lab3d/assets/index-*.js',
         'old': 'f.jsx(Ay,{children:f.jsx(jr,{})})',
         'new': 'f.jsx(Ay,{basename:"{prefix_base}",children:f.jsx(jr,{})})'},
    ],
    'random_uuid_polyfill_files': ['content/lab3d/index-offline.html'],
    'fixed_overlay_files': ['content/lab3d/index-offline.html'],
}


def _write_site(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / 'index.html').write_text(
        '<!doctype html><title>初识化学</title><h1>初识化学</h1>',
        encoding='utf-8')
    lab = tmp_path / 'content' / 'lab3d'
    (lab / 'assets').mkdir(parents=True)
    (lab / 'index-offline.html').write_text(
        "<script>var marker = '/content/lab3d';"
        "history.replaceState(null, '', target);</script>",
        encoding='utf-8')
    (lab / 'assets' / 'index-CCp-HNtK.js').write_text(
        'Ry.createRoot(document.getElementById("root")).render('
        'f.jsx(Ay,{children:f.jsx(jr,{})}));', encoding='utf-8')
    (tmp_path / 'plugin.json').write_text(
        json.dumps(_MANIFEST, ensure_ascii=False), encoding='utf-8')
    return tmp_path


@pytest.fixture(scope='module')
def app(tmp_path_factory):
    root = tmp_path_factory.mktemp('intro_plugins_root')
    _write_site(root / 'Introduction-Chemistry')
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


def _resource():
    return Resource.query.filter_by(builtin_key=CHEM_INTRO_KEY).order_by(
        Resource.id).first()


def _ensure_seed():
    return ensure_intro_plugin_resource(plugin_for_builtin_key(CHEM_INTRO_KEY))


def _setup(app, sfx):
    ids = {'classes': [], 'students': [], 'teachers': []}
    with app.app_context():
        SystemConfig.set(f'builtin_suppressed:{CHEM_INTRO_KEY}', '0')
        _ensure_seed()
        res = _resource()
        assert res is not None
        db.session.execute(resource_audience.delete().where(
            resource_audience.c.resource_id == res.id))
        subj = Subject(name=f'__ci_sub_{sfx}', sort_order=980)
        other = Subject(name=f'__ci_other_{sfx}', sort_order=981)
        db.session.add_all([subj, other])
        db.session.flush()

        def teacher(name, subject_ids):
            t = Teacher(username=f'__ci_t_{name}_{sfx}',
                        display_name=f'初识{name}', grade='高一')
            t.set_password('pass123456')
            db.session.add(t)
            db.session.flush()
            for sid in subject_ids:
                db.session.execute(teacher_subject.insert().values(
                    teacher_id=t.id, subject_id=sid))
            return t

        t_ok = teacher('ok', [subj.id])
        t_no = teacher('no', [other.id])
        c_ok = Class(name=f'__ci_c_ok_{sfx}')
        c_no = Class(name=f'__ci_c_no_{sfx}')
        db.session.add_all([c_ok, c_no])
        db.session.flush()
        t_ok.classes.append(c_ok)
        t_no.classes.append(c_no)
        s_ok = Student(name='初识学生', student_number=f'__ci_s_ok_{sfx}',
                       student_class=c_ok.name, class_id=c_ok.id,
                       has_changed_password=True)
        s_no = Student(name='其他学生', student_number=f'__ci_s_no_{sfx}',
                       student_class=c_no.name, class_id=c_no.id,
                       has_changed_password=True)
        s_ok.set_password('pass123456')
        s_no.set_password('pass123456')
        db.session.add_all([s_ok, s_no])
        db.session.add_all([
            ClassroomSession(class_id=c_ok.id, is_active=True),
            ClassroomSession(class_id=c_no.id, is_active=True)])
        db.session.execute(resource_audience.insert().values(
            resource_id=res.id, grade=None, subject_id=subj.id))
        db.session.commit()
        from app.blueprints.resources import _invalidate_audience_caches
        _invalidate_audience_caches()
        ids.update(
            res_id=res.id, subj=subj.id, other=other.id,
            t_ok=t_ok.id, t_no=t_no.id, c_ok=c_ok.id, c_no=c_no.id,
            s_ok=s_ok.id, s_no=s_no.id,
            classes=[c_ok.id, c_no.id],
            students=[s_ok.id, s_no.id],
            teachers=[t_ok.id, t_no.id])
    return ids


def _cleanup(app, ids):
    with app.app_context():
        db.session.execute(resource_audience.delete().where(
            resource_audience.c.resource_id == ids['res_id']))
        db.session.execute(teacher_class.delete().where(
            teacher_class.c.teacher_id.in_(ids['teachers'])))
        db.session.execute(teacher_subject.delete().where(
            teacher_subject.c.teacher_id.in_(ids['teachers'])))
        ClassroomSession.query.filter(
            ClassroomSession.class_id.in_(ids['classes'])).delete(
                synchronize_session=False)
        Student.query.filter(Student.id.in_(ids['students'])).delete(
            synchronize_session=False)
        Teacher.query.filter(Teacher.id.in_(ids['teachers'])).delete(
            synchronize_session=False)
        Class.query.filter(Class.id.in_(ids['classes'])).delete(
            synchronize_session=False)
        Subject.query.filter(Subject.id.in_(
            [ids['subj'], ids['other']])).delete(synchronize_session=False)
        db.session.commit()
        from app.blueprints.auth import invalidate_active_class_cache
        invalidate_active_class_cache()
        cache.clear()


def _readonly_client(app, teacher_id):
    with app.app_context():
        old = SystemConfig.get(TEACHER_READONLY_CODE_KEY) or ''
        code = f'chem-intro-code-{teacher_id}'
        SystemConfig.set(TEACHER_READONLY_CODE_KEY, code)
        db.session.commit()
    client = _client(
        app, is_teacher=True, teacher_id=teacher_id,
        teacher_name='初识教师', teacher_mode='readonly',
        readonly_code_fp=password_fingerprint(code))
    return client, old


def _restore_readonly_code(app, old):
    with app.app_context():
        SystemConfig.set(TEACHER_READONLY_CODE_KEY, old)
        db.session.commit()


def test_seed_creates_builtin_resource_and_lesson_tree(app):
    with app.app_context():
        _ensure_seed()
        res = _resource()
        assert res is not None
        assert res.is_builtin is True
        assert res.is_public is False
        assert res.url == CHEM_INTRO_URL
        assert res.show_in_student is True
        assert res.show_in_classroom is True
        assert res.subject is not None
        tree = json.loads(res.lesson_tree)
        assert tree[0]['items'][0]['src'] == CHEM_INTRO_URL
        assert tree[0]['items'][0]['visible']['student'] is True
    admin = _client(app, is_admin=True)
    html = admin.get('/admin/resources/audience').get_data(as_text=True)
    assert '初识化学' in html
    assert 'chem_intro' not in html  # 页面只展示标题，不暴露内部 key


def test_admin_can_open_site_and_lab3d_html_is_prefixed(app):
    admin = _client(app, is_admin=True)
    resp = admin.get('/chem-intro/')
    assert resp.status_code == 200
    assert '初识化学' in resp.get_data(as_text=True)
    assert '/static/js/intro-ai.js' in resp.get_data(as_text=True)
    assert 'id="introBack"' in resp.get_data(as_text=True)
    assert 'href="/"' in resp.get_data(as_text=True)
    assert 'ITSTUDY_COPYRIGHT' in resp.get_data(as_text=True)
    assert 'YINJUN' in resp.get_data(as_text=True)
    csp = resp.headers.get('Content-Security-Policy', '')
    # 插件页走 CSP sandbox 兼容策略（opaque origin 下 'self' 失效，
    # 退化为 scheme 级源），connect-src 为 scheme 级放行
    assert "connect-src http: https: wss: data: blob:" in csp
    html = admin.get('/chem-intro/content/lab3d/index-offline.html')
    assert html.status_code == 200
    body = html.get_data(as_text=True)
    assert "var marker = '/chem-intro/content/lab3d';" in body
    assert "history.replaceState(null, '', '/chem-intro' + target);" in body
    assert '/static/js/intro-ai.js' in body
    assert 'id="introBack"' in body
    assert 'ITSTUDY_RANDOMUUID_POLYFILL' in body
    js = admin.get('/content/lab3d/assets/index-CCp-HNtK.js')
    assert js.status_code == 200
    assert 'basename:"/chem-intro"' in js.get_data(as_text=True)
    assert '/static/js/intro-ai.js' not in js.get_data(as_text=True)
    alias = admin.get('/assets/index-CCp-HNtK.js')
    assert alias.status_code == 200
    assert 'basename:"/chem-intro"' in alias.get_data(as_text=True)


def test_authorized_teacher_can_use_in_edit_and_readonly(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        edit = _client(app, is_teacher=True, teacher_id=ids['t_ok'],
                       teacher_name='初识ok', teacher_mode='edit')
        assert edit.get('/chem-intro/').status_code == 200
        assert edit.get('/chem-intro/experiments').status_code == 200
        edit_lib = edit.get('/teacher/resource-library')
        assert edit_lib.status_code == 200
        assert 'href="/chem-intro/"' in edit_lib.get_data(as_text=True)
        assert edit.get(
            '/content/lab3d/assets/index-CCp-HNtK.js').status_code == 200
        readonly, old = _readonly_client(app, ids['t_ok'])
        try:
            resp = readonly.get('/chem-intro/')
            assert resp.status_code == 200, (
                resp.status_code, resp.headers.get('Location'))
            assert readonly.get(
                '/chem-intro/content/lab3d/index-offline.html').status_code == 200
            lib = readonly.get('/teacher/resource-library')
            assert lib.status_code == 200
            body = lib.get_data(as_text=True)
            assert 'href="/chem-intro/"' in body
            assert f'/study/lesson/{ids["res_id"]}?mode=classroom' not in body
        finally:
            _restore_readonly_code(app, old)
    finally:
        _cleanup(app, ids)


def test_unauthorized_teacher_and_student_are_denied(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        other_teacher = _client(
            app, is_teacher=True, teacher_id=ids['t_no'],
            teacher_name='初识no', teacher_mode='edit')
        assert other_teacher.get('/chem-intro/').status_code == 403
        other_student = _client(
            app, student_id=ids['s_no'], student_name='其他学生')
        assert other_student.get('/chem-intro/').status_code == 403
    finally:
        _cleanup(app, ids)


def test_student_follows_authorized_teacher_class(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        student = _client(app, student_id=ids['s_ok'],
                          student_name='初识学生')
        assert student.get('/chem-intro/').status_code == 200
        study = student.get('/study')
        assert study.status_code == 200
        study_body = study.get_data(as_text=True)
        assert 'href="/chem-intro/"' in study_body
        assert f'/study/lesson/{ids["res_id"]}' not in study_body
        lesson = student.get(f'/study/lesson/{ids["res_id"]}',
                             follow_redirects=True)
        assert lesson.status_code == 200
        assert '初识化学' in lesson.get_data(as_text=True)
    finally:
        _cleanup(app, ids)
