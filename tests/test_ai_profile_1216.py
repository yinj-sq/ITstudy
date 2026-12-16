# -*- coding: utf-8 -*-
"""AI 学情注入、元认知技能与学段校准回归（2026-12-16）。

- 新增 metacog 技能（注册表/正文/前端兜底/拼接优先级）；
- 学生对话系统提示注入「年级 + 最近错题摘要」，教师/管理员不注入；
- 流程图画板点评按学生年级校准语言难度，不再硬编码“初中生”；
- feynman.md 不再硬编码“初中生”。
"""
import json
import uuid
from datetime import datetime

import pytest

from app import create_app
from app.extensions import db
from app.models import (AIChatMessage, Class, Exam, ExamQuestion, Question,
                        Result, Student)

CSRF = 'ai-profile-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _setup_student(app, sfx, grade='高一', with_wrong=True):
    with app.app_context():
        cls = Class(name=f'__ap_cls_{sfx}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='学情学生', student_number=f'__ap_s_{sfx}',
                      student_class=cls.name, class_id=cls.id, grade=grade,
                      has_changed_password=True, is_activated=True)
        stu.set_password('pass123456')
        db.session.add(stu)
        exam = Exam(name=f'__ap_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True, is_collected=True,
                    duration=60, allow_view_results=True)
        db.session.add(exam)
        db.session.flush()
        q = Question(exam_id=exam.id, question_type='single',
                     content='二次函数顶点坐标求法错题内容摘要',
                     options='A.甲|B.乙', answer='A', score=10)
        db.session.add(q)
        db.session.flush()
        if with_wrong:
            db.session.add(Result(
                student_id=stu.id, exam_id=exam.id, exam_mode='exam',
                answers='{}', scores=json.dumps({str(q.id): 0}),
                total_score=0, grading_status='auto_graded',
                submit_time=datetime.now()))
        db.session.commit()
        return {'cls': cls.id, 'stu': stu.id, 'exam': exam.id, 'q': q.id}


def _cleanup(app, ids):
    with app.app_context():
        AIChatMessage.query.filter_by(student_id=ids['stu']).delete(
            synchronize_session=False)
        Result.query.filter_by(student_id=ids['stu']).delete(
            synchronize_session=False)
        ExamQuestion.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Question.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
        Student.query.filter_by(id=ids['stu']).delete(synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        db.session.commit()


def _fake_chat(monkeypatch):
    from app.blueprints import ai as ai_module
    seen = {}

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
        seen['messages'] = messages
        return True, '复盘回复', 200, 'stop', None

    monkeypatch.setattr(ai_module, '_resolve_effective_config', fake_resolve)
    monkeypatch.setattr(ai_module, '_call_chat', fake_call)
    return seen


def _post(client, path, payload):
    return client.post(path, json=payload, headers={'X-CSRFToken': CSRF})


def test_student_chat_injects_grade_and_recent_wrong_items(app, monkeypatch):
    seen = _fake_chat(monkeypatch)
    sfx = uuid.uuid4().hex[:8]
    ids = _setup_student(app, sfx, grade='高一', with_wrong=True)
    try:
        client = app.test_client()
        with client.session_transaction() as s:
            s.update(student_id=ids['stu'], student_name='学情学生',
                     student_class_id=None, csrf_token=CSRF)
        resp = _post(client, '/api/ai/chat', {
            'message': '帮我复盘一下最近的学习', 'use_page_context': False,
            'skills': ['metacog'],
        })
        assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
        assert resp.get_json()['skills'] == ['metacog']
        system = seen['messages'][0]['content']
        assert '[学生学情]' in system
        assert '年级：高一' in system
        assert '最近错题' in system
        assert '二次函数顶点坐标求法错题内容摘要' in system
        assert '<skill id="metacog"' in system
        assert '元认知复盘引导' in system
        assert '无关的内容' in system  # 学情仅用于调节难度，不得跑题
    finally:
        _cleanup(app, ids)


def test_teacher_admin_chat_has_no_student_profile(app, monkeypatch):
    seen = _fake_chat(monkeypatch)
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(is_admin=True, admin_name='管理员', csrf_token=CSRF)
    resp = _post(client, '/api/ai/chat', {
        'message': '备课问题', 'use_page_context': False,
    })
    assert resp.status_code == 200
    assert '[学生学情]' not in seen['messages'][0]['content']


def test_lesson_eval_uses_student_grade_for_audience(app, monkeypatch):
    from app.blueprints import ai as ai_module
    seen = _fake_chat(monkeypatch)
    sfx = uuid.uuid4().hex[:8]
    ids = _setup_student(app, sfx, grade='高二', with_wrong=False)
    try:
        client = app.test_client()
        with client.session_transaction() as s:
            s.update(student_id=ids['stu'], student_name='学情学生',
                     csrf_token=CSRF)
        payload = {
            'mode': 'flow', 'score': 76,
            'issues': ['判断框只有一条出边'],
            'nodes': [
                {'id': 'n1', 'shape': 'startend', 'text': '开始'},
                {'id': 'n2', 'shape': 'decision', 'text': '下雨吗'},
            ],
            'edges': [{'from': 'n1', 'to': 'n2', 'label': ''}],
        }
        resp = _post(client, '/api/ai/lesson_eval', payload)
        assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
        user_prompt = seen['messages'][1]['content']
        assert '请用高二学生能听懂的话' in user_prompt
        # 未指定年级时默认使用“中学生”
        default_prompt = ai_module._build_diagram_eval_prompt(payload)
        assert '请用中学生能听懂的话' in default_prompt
    finally:
        _cleanup(app, ids)


def test_ai_skill_and_prompt_contracts():
    feynman = open('app/skills/feynman.md', encoding='utf-8').read()
    assert '初中生' not in feynman
    assert '中学生' in feynman
    metacog = open('app/skills/metacog.md', encoding='utf-8').read()
    assert len(metacog) > 300 and '归因' in metacog
    chat = open('static/js/ai-chat.js', encoding='utf-8').read()
    assert "id:'metacog'" in chat
    ai_src = open('app/blueprints/ai.py', encoding='utf-8').read()
    assert '请用初中生' not in ai_src
    assert '_student_profile_prompt' in ai_src
