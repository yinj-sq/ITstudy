# -*- coding: utf-8 -*-
"""安全快修回归（2026-12-16）：
- 问卷 CSV 导出所有单元格套 excel_safe（防公式注入）；
- 教师「本次登录生效」AI 临时配置的 api_key 加密后再入缓存，
  兼容历史明文缓存条目；
- 容器入口处理 SIGTERM/SIGINT 优雅关闭 Waitress，compose 启用 init。
"""
import csv
import io
import json
import uuid

import pytest

from app import create_app
from app.extensions import cache, db
from app.models import (Class, Resource, Student, Survey, SurveyAnswer,
                        SurveyQuestion, Teacher)

CSRF = 'hardening-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def test_survey_csv_formula_injection_escaped(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__hd_cls_{sfx}')
        teacher = Teacher(username=f'__hd_t_{sfx}', display_name='安全测试教师')
        teacher.set_password('pass123456')
        stu = Student(name='=SUM(1,1)', student_number=f'__hd_s_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, teacher, stu])
        db.session.flush()
        stu.class_id = cls.id
        res = Resource(title=f'__hd_res_{sfx}', url='',
                       creator_type='teacher', creator_teacher_id=teacher.id,
                       creator_name='安全测试教师')
        db.session.add(res)
        db.session.flush()
        survey = Survey(resource_id=res.id, title='公式注入测试',
                        status='published', is_anonymous=False)
        db.session.add(survey)
        db.session.flush()
        q = SurveyQuestion(survey_id=survey.id, q_type='text',
                           title='=HYPERLINK("http://evil.example")',
                           sort_order=1)
        db.session.add(q)
        db.session.flush()
        db.session.add(SurveyAnswer(
            survey_id=survey.id, student_id=stu.id,
            answers=json.dumps({str(q.id): '=cmd|calc'})))
        db.session.commit()
        ids = dict(teacher=teacher.id, stu=stu.id, cls=cls.id,
                   res=res.id, survey=survey.id)
    try:
        client = app.test_client()
        with client.session_transaction() as s:
            s['is_teacher'] = True
            s['teacher_id'] = ids['teacher']
            s['teacher_mode'] = 'edit'
            s['csrf_token'] = CSRF
        resp = client.get(f"/teacher/surveys/{ids['survey']}/results.csv")
        assert resp.status_code == 200
        text = resp.get_data(as_text=True).lstrip('﻿')
        rows = list(csv.reader(io.StringIO(text)))
        assert len(rows) == 2
        dangerous = [c for row in rows for c in row
                     if c[:1] in ('=', '+', '-', '@')]
        assert not dangerous, f'CSV 存在未转义的公式单元格: {dangerous}'
        assert any(c.startswith("'=HYPERLINK") for c in rows[0])
        assert any(c.startswith("'=SUM(1,1)") for c in rows[1])
        assert any(c.startswith("'=cmd|calc") for c in rows[1])
    finally:
        with app.app_context():
            SurveyAnswer.query.filter_by(survey_id=ids['survey']).delete(
                synchronize_session=False)
            SurveyQuestion.query.filter_by(survey_id=ids['survey']).delete(
                synchronize_session=False)
            Survey.query.filter_by(id=ids['survey']).delete(
                synchronize_session=False)
            Resource.query.filter_by(id=ids['res']).delete(
                synchronize_session=False)
            Student.query.filter_by(id=ids['stu']).delete(
                synchronize_session=False)
            Teacher.query.filter_by(id=ids['teacher']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
            db.session.commit()


def test_transient_teacher_ai_key_encrypted_in_cache(app):
    from app.blueprints import ai as ai_module
    tid = 424242
    key = ai_module._teacher_transient_key(tid)
    with app.app_context():
        try:
            ai_module._set_teacher_transient_config(tid, {
                'api_url': 'https://ai.example/v1',
                'api_key': 'sk-plain-123456',
                'model': 'mock-model', 'provider': 'openai',
            })
            raw = cache.get(key)
            assert isinstance(raw, dict)
            assert raw['api_key'] != 'sk-plain-123456'
            assert raw['api_key'].startswith('enc:v1:')
            got = ai_module._get_teacher_transient_config(tid)
            assert got['api_key'] == 'sk-plain-123456'
            assert got['api_url'] == 'https://ai.example/v1'

            # 升级前写入的明文缓存条目仍可读取（不要求用户重新配置）
            cache.set(key, {
                'api_url': 'https://ai.example/v1',
                'api_key': 'sk-legacy-plain',
                'model': 'mock-model', 'provider': 'openai',
            }, timeout=60)
            legacy = ai_module._get_teacher_transient_config(tid)
            assert legacy['api_key'] == 'sk-legacy-plain'
        finally:
            ai_module._clear_teacher_transient_config(tid)


def test_entrypoint_sigterm_closes_server(monkeypatch):
    import entrypoint
    captured = {}

    class FakeServer:
        def close(self):
            captured['closed'] = True

    real_handlers = {}

    def fake_signal(sig, handler):
        real_handlers[sig] = handler

    monkeypatch.setattr('signal.signal', fake_signal)
    entrypoint._install_shutdown_handlers(FakeServer())
    handlers = [h for h in real_handlers.values() if callable(h)]
    assert handlers, '未注册 SIGTERM/SIGINT 处理器'
    handlers[0](15, None)
    assert captured.get('closed') is True, '收到信号后未关闭 Waitress 服务器'
    src = open('entrypoint.py', encoding='utf-8').read()
    assert 'create_server' in src and 'SIGTERM' in src
    compose = open('docker-compose.yml', encoding='utf-8').read()
    assert 'init: true' in compose
