# -*- coding: utf-8 -*-
"""教师控制学生端 AI 配置模式回归（2026-12-04）。

- 管理员选择 config_mode='teacher' 时，学生配置来源由“当节上课老师”决定；
- 教师 follow：使用教师本人配置（无需额外共享）；
- 教师 self：学生必须自行配置，状态接口显示配置引导；
- 教师编辑模式可保存 student_config_mode；管理员配置模式接受 teacher。
"""
import uuid

import pytest
from flask import session as flask_session

from app import create_app
from app.blueprints.ai import _resolve_effective_config
from app.extensions import db
from app.models import (AIConfig, Class, Resource, Student, StudentAIConfig,
                        Teacher, TeacherAIConfig, TeachingSession,
                        teacher_class, teacher_subject)

CSRF = 'ai-teacher-control-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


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


def _setup(app):
    sfx = uuid.uuid4().hex[:8]
    ids = {}
    with app.app_context():
        cls = Class(name=f'__ai_ctrl_cls_{sfx}')
        teacher = Teacher(username=f'__ai_ctrl_t_{sfx}',
                          display_name='控制教师', grade='高一')
        teacher.set_password('pass123456')
        res = Resource(title=f'__ai_ctrl_res_{sfx}', url='')
        db.session.add_all([cls, teacher, res])
        db.session.flush()
        teacher.classes.append(cls)
        student = Student(name='控制学生', student_number=f'__ai_ctrl_s_{sfx}',
                          student_class=cls.name, class_id=cls.id,
                          has_changed_password=True)
        student.set_password('pass123456')
        db.session.add(student)
        db.session.flush()
        cfg = AIConfig.query.first()
        created_cfg = cfg is None
        if cfg is None:
            cfg = AIConfig()
            db.session.add(cfg)
        old_cfg = {
            'api_url': cfg.api_url, 'model': cfg.model,
            'api_key': cfg.api_key, 'enabled': cfg.enabled,
            'config_mode': cfg.config_mode,
        }
        cfg.api_url = 'https://1.1.1.1/v1'
        cfg.model = 'mock-model'
        cfg.api_key = 'sk-test'
        cfg.enabled = True
        cfg.config_mode = 'teacher'
        tc = TeacherAIConfig(teacher_id=teacher.id)
        tc.api_url = 'https://1.1.1.1/v1'
        tc.api_key = 'sk-test'
        tc.model = 'teacher-model'
        tc.student_config_mode = 'follow'
        db.session.add(tc)
        db.session.add(TeachingSession(
            resource_id=res.id, teacher_id=teacher.id, teacher_name='控制教师',
            class_id=cls.id, status='active'))
        db.session.commit()
        ids.update(cls=cls.id, teacher=teacher.id, student=student.id,
                   res=res.id, cfg=cfg.id, created_cfg=created_cfg,
                   old_cfg=old_cfg)
    return ids


def _cleanup(app, ids):
    with app.app_context():
        TeachingSession.query.filter_by(class_id=ids['cls']).delete(
            synchronize_session=False)
        StudentAIConfig.query.filter_by(student_id=ids['student']).delete(
            synchronize_session=False)
        TeacherAIConfig.query.filter_by(teacher_id=ids['teacher']).delete(
            synchronize_session=False)
        db.session.execute(teacher_class.delete().where(
            teacher_class.c.teacher_id == ids['teacher']))
        db.session.execute(teacher_subject.delete().where(
            teacher_subject.c.teacher_id == ids['teacher']))
        Student.query.filter_by(id=ids['student']).delete(
            synchronize_session=False)
        Teacher.query.filter_by(id=ids['teacher']).delete(
            synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        Resource.query.filter_by(id=ids['res']).delete(synchronize_session=False)
        cfg = db.session.get(AIConfig, ids['cfg'])
        if ids['created_cfg']:
            if cfg:
                db.session.delete(cfg)
        elif cfg:
            for k, v in ids['old_cfg'].items():
                setattr(cfg, k, v)
        db.session.commit()


def test_status_follow_uses_current_teacher_config(app):
    ids = _setup(app)
    try:
        student = _client(app, student_id=ids['student'], student_name='控制学生')
        data = student.get('/api/ai/status').get_json()
        assert data['enabled'] is True
        assert data['config_mode'] == 'teacher_shared'
        assert data['shared_teacher_name'] == '控制教师'
        with app.test_request_context('/'):
            flask_session['student_id'] = ids['student']
            ok, cfg, status = _resolve_effective_config()
            assert ok is True and status == 200
            assert cfg['config_mode'] == 'teacher_shared'
            assert cfg['model'] == 'teacher-model'
    finally:
        _cleanup(app, ids)


def test_status_self_requires_student_config(app):
    ids = _setup(app)
    try:
        with app.app_context():
            tc = TeacherAIConfig.query.filter_by(
                teacher_id=ids['teacher']).first()
            tc.student_config_mode = 'self'
            db.session.commit()
        student = _client(app, student_id=ids['student'], student_name='控制学生')
        data = student.get('/api/ai/status').get_json()
        assert data['enabled'] is True
        assert data['config_mode'] == 'student'
        assert data['student_configured'] is False
        with app.test_request_context('/'):
            flask_session['student_id'] = ids['student']
            ok, msg, status = _resolve_effective_config()
            assert ok is False and status == 403
            assert '配置' in msg
        with app.app_context():
            sc = StudentAIConfig(student_id=ids['student'])
            sc.api_url = 'https://1.1.1.1/v1'
            sc.api_key = 'sk-student'
            sc.model = 'student-model'
            db.session.add(sc)
            db.session.commit()
        data = student.get('/api/ai/status').get_json()
        assert data['config_mode'] == 'student'
        assert data['student_configured'] is True
        with app.test_request_context('/'):
            flask_session['student_id'] = ids['student']
            ok, cfg, status = _resolve_effective_config()
            assert ok is True and cfg['config_mode'] == 'student'
            assert cfg['model'] == 'student-model'
    finally:
        _cleanup(app, ids)


def test_teacher_can_save_student_source_and_admin_accepts_teacher(app):
    ids = _setup(app)
    try:
        teacher = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                          teacher_name='控制教师', teacher_mode='edit')
        page = teacher.get('/teacher/ai_config')
        assert page.status_code == 200
        assert '学生端 AI 配置来源' in page.get_data(as_text=True)
        resp = teacher.post('/api/ai/teacher_config',
                            json={'student_config_mode': 'self'},
                            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200
        with app.app_context():
            tc = TeacherAIConfig.query.filter_by(
                teacher_id=ids['teacher']).first()
            assert tc.student_config_mode == 'self'
        admin = _client(app, is_admin=True)
        admin_page = admin.get('/admin/ai_config')
        assert admin_page.status_code == 200
        assert '教师控制学生端配置' in admin_page.get_data(as_text=True)
        resp = admin.post('/admin/ai_config/save',
                          json={'config_mode': 'teacher'},
                          headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200
        with app.app_context():
            assert AIConfig.query.first().config_mode == 'teacher'
    finally:
        _cleanup(app, ids)
