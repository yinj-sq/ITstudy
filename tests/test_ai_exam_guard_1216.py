# -*- coding: utf-8 -*-
"""考试/练习作答期间禁用 AI 助手回归（2026-12-16）。

- 学生存在未交卷且未超时的开考记录时，/api/ai/chat、/api/ai/chat/stream、
  /api/ai/lesson_eval、/api/ai/image 一律 403（code=exam_in_progress），
  且不得写入 AIChatMessage；
- 超时残留记录、已交卷（记录已删）不拦截；教师/管理员不受影响；
- /api/ai/status 返回 exam_in_progress 供前端隐藏入口；
- 在线考试页面不渲染 AI 悬浮入口（hide_ai_fab），考试列表页仍正常渲染。
"""
import uuid
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.extensions import db
from app.models import (AIChatMessage, Class, Exam, ExamAttempt, Log, Result,
                        Student)

CSRF = 'ai-exam-guard-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _make_student(app, suffix=''):
    with app.app_context():
        cls = Class(name=f'__ai_guard_cls_{suffix}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='考试学生', student_number=f'__aig_s_{suffix}',
                      student_class=cls.name, class_id=cls.id,
                      has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add(stu)
        db.session.commit()
        return cls.id, stu.id


def _make_exam(app, suffix='', **kw):
    with app.app_context():
        exam = Exam(name=f'__aig_exam_{suffix}', **kw)
        db.session.add(exam)
        db.session.commit()
        return exam.id


def _cleanup(app, class_id, stu_id, exam_id=None):
    with app.app_context():
        AIChatMessage.query.filter_by(student_id=stu_id).delete(
            synchronize_session=False)
        Log.query.filter(Log.user_type == 'student',
                         Log.user_id == stu_id).delete(synchronize_session=False)
        Result.query.filter_by(student_id=stu_id).delete(synchronize_session=False)
        ExamAttempt.query.filter_by(student_id=stu_id).delete(
            synchronize_session=False)
        if exam_id:
            ExamAttempt.query.filter_by(exam_id=exam_id).delete(
                synchronize_session=False)
            Exam.query.filter_by(id=exam_id).delete(synchronize_session=False)
        Student.query.filter_by(id=stu_id).delete(synchronize_session=False)
        Class.query.filter_by(id=class_id).delete(synchronize_session=False)
        db.session.commit()


def _student_client(app, stu_id, class_id=None):
    client = app.test_client()
    with client.session_transaction() as s:
        s['student_id'] = stu_id
        s['student_name'] = '考试学生'
        s['student_class_id'] = class_id
        s['csrf_token'] = CSRF
    return client


def _make_attempt(app, stu_id, exam_id, start_time=None):
    with app.app_context():
        db.session.add(ExamAttempt(
            student_id=stu_id, exam_id=exam_id,
            start_time=start_time or datetime.now()))
        db.session.commit()


def _fake_chat(monkeypatch):
    from app.blueprints import ai as ai_module

    def fake_resolve():
        return True, {
            'api_key': 'server-key', 'api_url': 'https://ai.example/v1',
            'model': 'server-model', 'provider': 'openai',
            'max_tokens': 2048, 'temperature': 0.7,
            'needs_dns_pinning': False, 'config_mode': 'admin',
            'vision_enabled': False,
        }, 200

    def fake_call(provider, api_key, api_url, model, messages, max_tokens,
                  temperature, stream=False, needs_dns_pinning=False,
                  timeout=120, deepseek_options=None):
        return True, '正常回复', 200, 'stop', None

    monkeypatch.setattr(ai_module, '_resolve_effective_config', fake_resolve)
    monkeypatch.setattr(ai_module, '_call_chat', fake_call)


def _post(client, path, payload):
    return client.post(path, json=payload, headers={'X-CSRFToken': CSRF})


def test_blocked_endpoints_in_live_exam(app, monkeypatch):
    _fake_chat(monkeypatch)
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id = _make_student(app, sfx)
    exam_id = _make_exam(app, sfx, duration=60, exam_mode='exam')
    _make_attempt(app, stu_id, exam_id)
    try:
        client = _student_client(app, stu_id, class_id)
        for path, payload in (
            ('/api/ai/chat', {'message': '这题怎么做', 'use_page_context': False}),
            ('/api/ai/chat/stream', {'message': '这题怎么做', 'use_page_context': False}),
            ('/api/ai/lesson_eval', {'mode': 'flow', 'nodes': [{'text': '开始'}]}),
            ('/api/ai/image', {'message': '画一只猫'}),
        ):
            resp = _post(client, path, payload)
            assert resp.status_code == 403, f'{path} 应被考试守卫拒绝: {resp.status_code}'
            body = resp.get_json() or {}
            assert body.get('code') == 'exam_in_progress', f'{path} 响应异常: {body}'
            assert body.get('success') is False
        with app.app_context():
            assert AIChatMessage.query.filter_by(student_id=stu_id).count() == 0

        status = client.get('/api/ai/status').get_json()
        assert status['exam_in_progress'] is True
    finally:
        _cleanup(app, class_id, stu_id, exam_id)


def test_not_blocked_without_attempt_or_after_stale(app, monkeypatch):
    _fake_chat(monkeypatch)
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id = _make_student(app, sfx)
    exam_id = _make_exam(app, sfx, duration=60, exam_mode='exam')
    try:
        client = _student_client(app, stu_id, class_id)
        # 无开考记录：正常进入聊天（不再被考试守卫拦截）
        resp = _post(client, '/api/ai/chat', {
            'message': '你好', 'use_page_context': False})
        assert resp.status_code == 200, resp.get_data(as_text=True)[:200]
        assert client.get('/api/ai/status').get_json()['exam_in_progress'] is False

        # 超时残留（时长 60 分钟 + 宽限 5 分钟，已过去 2 小时）：不拦截
        _make_attempt(app, stu_id, exam_id,
                      start_time=datetime.now() - timedelta(hours=2))
        resp = _post(client, '/api/ai/chat', {
            'message': '超时后提问', 'use_page_context': False})
        assert resp.status_code == 200, resp.get_data(as_text=True)[:200]
        assert (resp.get_json() or {}).get('code') != 'exam_in_progress'
    finally:
        _cleanup(app, class_id, stu_id, exam_id)


def test_practice_attempt_blocks_until_submitted(app, monkeypatch):
    _fake_chat(monkeypatch)
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id = _make_student(app, sfx)
    exam_id = _make_exam(app, sfx, duration=None, exam_mode='practice')
    _make_attempt(app, stu_id, exam_id)
    try:
        client = _student_client(app, stu_id, class_id)
        resp = _post(client, '/api/ai/chat', {
            'message': '练习中提问', 'use_page_context': False})
        assert resp.status_code == 403
        assert (resp.get_json() or {}).get('code') == 'exam_in_progress'

        # 练习提交后开考记录被清除：AI 恢复（交卷后再请教）
        with app.app_context():
            ExamAttempt.query.filter_by(
                student_id=stu_id, exam_id=exam_id).delete(
                synchronize_session=False)
            db.session.commit()
        resp = _post(client, '/api/ai/chat', {
            'message': '交卷后提问', 'use_page_context': False})
        assert resp.status_code == 200, resp.get_data(as_text=True)[:200]
    finally:
        _cleanup(app, class_id, stu_id, exam_id)


def test_teacher_and_admin_not_blocked(app):
    from app.blueprints.ai import _exam_in_progress
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id = _make_student(app, sfx)
    exam_id = _make_exam(app, sfx, duration=60, exam_mode='exam')
    _make_attempt(app, stu_id, exam_id)
    try:
        for sess in ({'is_teacher': True, 'teacher_id': 1},
                     {'is_admin': True, 'admin_name': '管理员'},
                     {'student_id': stu_id, 'is_teacher': True}):
            with app.test_request_context('/api/ai/status'):
                from flask import session as flask_session
                flask_session.update(sess)
                assert _exam_in_progress() is False, sess
    finally:
        _cleanup(app, class_id, stu_id, exam_id)


def test_online_exam_page_hides_ai_entry(app):
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id = _make_student(app, sfx)
    exam_id = _make_exam(app, sfx, duration=60, exam_mode='exam',
                         is_active=True, is_visible=True, is_enabled=True)
    try:
        client = _student_client(app, stu_id, class_id)
        resp = client.get(f'/online_exam/{exam_id}')
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert 'aiFabLazy' not in html

        # 对照：考试列表页仍正常渲染 AI 入口（隐藏仅限作答页）
        list_html = client.get('/exam').get_data(as_text=True)
        assert 'aiFabLazy' in list_html
    finally:
        _cleanup(app, class_id, stu_id, exam_id)
