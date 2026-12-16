# -*- coding: utf-8 -*-
"""密码强度策略与教师/管理员首次登录强制改密回归（2026-12-16）。"""
import uuid

import pytest

from app import create_app
from app.extensions import cache, db
from app.models import AdminAccount, Student, SystemConfig, Teacher
from app.services.password_policy import (
    FORCE_PASSWORD_CHANGE_KEY, PASSWORD_POLICY_KEY, generate_temp_password,
    validate_password)

CSRF = 'pwpolicy-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


def _client(app, **sess):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return c


def _with_app(app, **pairs):
    with app.app_context():
        for key, value in pairs.items():
            SystemConfig.set(key, 'true' if value else 'false')
        db.session.commit()
        SystemConfig._invalidate_cache()


def test_validate_password_and_generated_temp_password(app):
    try:
        _with_app(app, **{PASSWORD_POLICY_KEY: False})
        assert validate_password('123456')[0] is True
        assert validate_password('')[0] is False
        assert validate_password('12345')[0] is False
        # 默认关闭策略：不校验复杂度
        with app.app_context():
            assert generate_temp_password().isdigit()

        _with_app(app, **{PASSWORD_POLICY_KEY: True})
        with app.app_context():
            assert validate_password('12345678')[0] is False  # 弱口令/仅数字
            assert validate_password('abcdefgh')[0] is False  # 类别不足
            ok, msg = validate_password('Strong#1234')
            assert ok is True, msg
            # 3 类字符（大小写+数字）满足
            assert validate_password('Abcd1234')[0] is True
            ok, msg = validate_password('Strong#1234', username='Strong#1234')
            assert ok is False and '用户名' in msg
            ok, msg = validate_password('Strong#1234', student_number='Strong#1234')
            assert ok is False and '学号' in msg
            temp = generate_temp_password()
            assert validate_password(temp)[0] is True
    finally:
        _with_app(app, **{PASSWORD_POLICY_KEY: False})


def test_student_change_password_enforces_policy_when_enabled(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        stu = Student(name='改密学生', student_number=f'__pw_s_{sfx}',
                      has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add(stu)
        db.session.commit()
        sid = stu.id
    client = _client(app, student_id=sid, student_name='改密学生')
    try:
        _with_app(app, **{PASSWORD_POLICY_KEY: True})
        resp = client.post('/change-password', data={
            'csrf_token': CSRF, 'old_password': 'pass123456',
            'new_password': '123456', 'confirm_password': '123456'},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200
        assert '密码' in resp.get_data(as_text=True)
        with app.app_context():
            stu = db.session.get(Student, sid)
            assert stu.check_password('pass123456')  # 弱密码未生效
        resp = client.post('/change-password', data={
            'csrf_token': CSRF, 'old_password': 'pass123456',
            'new_password': 'Strong#1234', 'confirm_password': 'Strong#1234'},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code in (302, 303)
        with app.app_context():
            stu = db.session.get(Student, sid)
            assert stu.check_password('Strong#1234')
            assert stu.has_changed_password is True
    finally:
        _with_app(app, **{PASSWORD_POLICY_KEY: False})
        with app.app_context():
            Student.query.filter_by(id=sid).delete()
            db.session.commit()


def test_teacher_and_admin_forced_password_change_switch(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        teacher = Teacher(username=f'__pw_t_{sfx}', display_name='强制教师',
                          has_changed_password=False)
        teacher.set_password('InitPass#123')
        admin_user = AdminAccount(username=f'__pw_a_{sfx}',
                                  display_name='强制管理员',
                                  has_changed_password=False)
        admin_user.set_password('InitPass#123')
        db.session.add_all([teacher, admin_user])
        db.session.commit()
        tid, aid = teacher.id, admin_user.id
    teacher_client = _client(app, is_teacher=True, teacher_id=tid,
                             teacher_name='强制教师', teacher_mode='edit')
    admin_client = _client(app, is_admin=True, admin_account_id=aid,
                           admin_name='强制管理员')
    try:
        # 开关关闭时（默认）不强制跳转
        _with_app(app, **{FORCE_PASSWORD_CHANGE_KEY: False})
        resp = teacher_client.get('/teacher/dashboard')
        assert resp.status_code != 302 or '/change-password' not in (
            resp.headers.get('Location') or '')
        resp = admin_client.get('/admin/dashboard')
        assert resp.status_code != 302 or '/change-password' not in (
            resp.headers.get('Location') or '')

        # 开启后首次访问被重定向到改密页，API 返回 403
        _with_app(app, **{FORCE_PASSWORD_CHANGE_KEY: True})
        cache.clear()
        resp = teacher_client.get('/teacher/dashboard')
        assert resp.status_code in (302, 303)
        assert '/change-password' in resp.headers['Location']
        resp = teacher_client.get('/api/notifications/unread_count')
        assert resp.status_code == 403
        assert resp.json.get('code') == 403
        resp = admin_client.get('/admin/dashboard')
        assert resp.status_code in (302, 303)
        assert '/change-password' in resp.headers['Location']

        # 教师完成改密后恢复访问
        resp = teacher_client.post('/change-password', data={
            'csrf_token': CSRF, 'old_password': 'InitPass#123',
            'new_password': 'NewPass#1234',
            'confirm_password': 'NewPass#1234'},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code in (302, 303)
        with app.app_context():
            t_row = db.session.get(Teacher, tid)
            assert t_row.check_password('NewPass#1234')
            assert t_row.has_changed_password is True
        resp = teacher_client.get('/teacher/dashboard')
        assert resp.status_code == 200

        # 管理员完成改密后恢复访问
        resp = admin_client.post('/change-password', data={
            'csrf_token': CSRF, 'old_password': 'InitPass#123',
            'new_password': 'AdminPass#123',
            'confirm_password': 'AdminPass#123'},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code in (302, 303)
        with app.app_context():
            a_row = db.session.get(AdminAccount, aid)
            assert a_row.check_password('AdminPass#123')
            assert a_row.has_changed_password is True
        resp = admin_client.get('/admin/dashboard')
        assert resp.status_code == 200
    finally:
        _with_app(app, **{FORCE_PASSWORD_CHANGE_KEY: False})
        cache.clear()
        with app.app_context():
            Teacher.query.filter_by(id=tid).delete()
            AdminAccount.query.filter_by(id=aid).delete()
            db.session.commit()
