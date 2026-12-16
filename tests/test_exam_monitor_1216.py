# -*- coding: utf-8 -*-
"""考试防作弊辅助（切屏计数 + 考试期再次登录提示）回归（2026-12-16）。

- 学生登录时若存在未交卷且未超时的开考记录，累计 relogin_count；
  超时残留开考记录不计入；
- 交卷时客户端上报的 __monitor__（切屏次数/离开秒数）校验裁剪后与
  relogin_count 一并存入 Result.monitor，且不混入 answers 存档；
- 考试页渲染再次登录提醒；SPA 试卷接口返回 relogin_count；
- 批改中心展示行为徽标（仅供参考）。
"""
import json
import uuid
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamAttempt, ExamQuestion, Log, Question,
                        Result, Student)

CSRF = 'monitor-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _setup(app, suffix, with_attempt=True, start_time=None):
    with app.app_context():
        cls = Class(name=f'__mon_cls_{suffix}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='监控测试学生', student_number=f'__mon_s_{suffix}',
                      student_class=cls.name, class_id=cls.id,
                      has_changed_password=True, is_activated=True)
        stu.set_password('pass123456')
        db.session.add(stu)
        exam = Exam(name=f'__mon_exam_{suffix}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=60, allow_view_results=True)
        db.session.add(exam)
        db.session.flush()
        q = Question(exam_id=exam.id, question_type='single',
                     content='监控测试题', options='A.甲|B.乙',
                     answer='A', score=10)
        db.session.add(q)
        db.session.flush()
        if with_attempt:
            db.session.add(ExamAttempt(
                student_id=stu.id, exam_id=exam.id,
                start_time=start_time or datetime.now()))
        db.session.commit()
        return {'cls': cls.id, 'stu': stu.id, 'exam': exam.id, 'q': q.id}


def _cleanup(app, ids):
    with app.app_context():
        Result.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Log.query.filter(Log.user_type == 'student',
                         Log.user_id == ids['stu']).delete(
            synchronize_session=False)
        ExamAttempt.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        ExamQuestion.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Question.query.filter_by(id=ids['q']).delete(
            synchronize_session=False)
        Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
        Student.query.filter_by(id=ids['stu']).delete(synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        db.session.commit()


def _client(app, ids):
    client = app.test_client()
    with client.session_transaction() as s:
        s['student_id'] = ids['stu']
        s['student_name'] = '监控测试学生'
        s['student_class_id'] = ids['cls']
        s['csrf_token'] = CSRF
    return client


def test_note_exam_relogin_counts_active_attempt_only(app):
    from app.services import exam_access
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            assert exam_access.note_exam_relogin(ids['stu']) == 1
            attempt = ExamAttempt.query.filter_by(
                student_id=ids['stu'], exam_id=ids['exam']).one()
            assert exam_access.attempt_relogin_count(attempt) == 1
            data = json.loads(attempt.monitor)
            assert data['relogin_count'] == 1
            assert isinstance(data.get('relogin_ips'), list)

            assert exam_access.note_exam_relogin(ids['stu']) == 1
            db.session.refresh(attempt)
            assert exam_access.attempt_relogin_count(attempt) == 2

            # 超时残留开考记录：不计入再次登录（避免长年累计误导教师）
            attempt.start_time = datetime.now() - timedelta(hours=2)
            db.session.commit()
            assert exam_access.note_exam_relogin(ids['stu']) == 0
            db.session.refresh(attempt)
            assert exam_access.attempt_relogin_count(attempt) == 2
    finally:
        _cleanup(app, ids)


def test_sanitize_client_monitor_bounds():
    from app.blueprints.online_exam import _sanitize_client_monitor
    assert _sanitize_client_monitor(None) == {
        'switch_count': 0, 'away_seconds': 0}
    assert _sanitize_client_monitor({'switch_count': 3, 'away_seconds': 12}) == {
        'switch_count': 3, 'away_seconds': 12}
    assert _sanitize_client_monitor({
        'switch_count': 999999, 'away_seconds': -50}) == {
        'switch_count': 10000, 'away_seconds': 0}
    assert _sanitize_client_monitor({
        'switch_count': 'abc', 'away_seconds': None}) == {
        'switch_count': 0, 'away_seconds': 0}


def test_submit_persists_monitor_without_polluting_answers(app):
    from app.services import exam_access
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            exam_access.note_exam_relogin(ids['stu'])
        client = _client(app, ids)
        resp = client.post(
            f"/submit_exam/{ids['exam']}",
            json={str(ids['q']): 'A',
                  '__monitor__': {'switch_count': 2, 'away_seconds': 15}},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
        assert resp.get_json()['success'] is True
        with app.app_context():
            r = Result.query.filter_by(
                exam_id=ids['exam'], student_id=ids['stu']).one()
            assert r.monitor_dict == {
                'switch_count': 2, 'away_seconds': 15, 'relogin_count': 1}
            answers = json.loads(r.answers)
            assert '__monitor__' not in answers
            assert answers.get(str(ids['q'])) == 'A'
            assert r.total_score == 10
    finally:
        _cleanup(app, ids)


def test_pages_expose_relogin_notice(app):
    from app.services import exam_access
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            exam_access.note_exam_relogin(ids['stu'])
        client = _client(app, ids)
        api = client.get(f"/api/exams/{ids['exam']}").get_json()
        assert api['success'] is True
        assert api['data']['relogin_count'] == 1
        html = client.get(f"/online_exam/{ids['exam']}").get_data(as_text=True)
        assert '再次登录' in html and '1 次' in html
        assert 'aiFabLazy' not in html
    finally:
        _cleanup(app, ids)


def test_monitor_frontend_contracts():
    spa = open('frontend/views/ExamTake.js', encoding='utf-8').read()
    tpl = open('templates/online_exam.html', encoding='utf-8').read()
    grading = open('templates/admin_grading.html', encoding='utf-8').read()
    assert '__monitor__' in spa and 'visibilitychange' in spa
    assert 'reloginCount' in spa and 'relogin_count' in spa
    assert '__monitor__' in tpl and 'snapshot' in tpl
    assert 'visibilitychange' in tpl and 'relogin_count' in tpl
    assert 'monitor_dict' in grading
