# -*- coding: utf-8 -*-
"""结果页题目解析渲染与练习提交即反馈回归（2026-12-16）。

- 考试模式：未收卷时 SSR/API 均不返回答案与解析，且查看结果不会把隐藏
  内容写回题库（ORM 脏写回）；
- 考试模式收卷后：SSR 渲染解析、API 返回 answer/analysis；
- 练习模式：未收卷（含待人工批改）提交后即可看到答案与解析。
"""
import json
import uuid
from datetime import datetime

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamAttempt, ExamQuestion, Question,
                        Result, Student)

CSRF = 'result-analysis-csrf'
ANSWER = '标准答案XYZ'
ANALYSIS = '解析文本XYZ，解题思路说明。'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _make_case(app, suffix, mode='exam', is_collected=False,
               grading_status='auto_graded'):
    with app.app_context():
        cls = Class(name=f'__ra_cls_{suffix}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='解析测试学生', student_number=f'__ra_s_{suffix}',
                      student_class=cls.name, class_id=cls.id,
                      has_changed_password=True, is_activated=True)
        stu.set_password('pass123456')
        db.session.add(stu)
        exam = Exam(name=f'__ra_exam_{suffix}', exam_mode=mode,
                    is_active=True, is_visible=True, is_enabled=True,
                    is_collected=is_collected,
                    collected_at=datetime.now() if is_collected else None,
                    allow_view_results=True, duration=60)
        db.session.add(exam)
        db.session.flush()
        q = Question(exam_id=exam.id, question_type='fill',
                     content='请填写：____', answer=ANSWER, analysis=ANALYSIS,
                     score=10)
        db.session.add(q)
        db.session.flush()
        res = Result(student_id=stu.id, exam_id=exam.id, exam_mode=mode,
                     answers=json.dumps({str(q.id): '学生作答ABC'}),
                     scores=json.dumps({str(q.id): 0}),
                     total_score=0, grading_status=grading_status,
                     submit_time=datetime.now())
        db.session.add(res)
        db.session.commit()
        return {'cls': cls.id, 'stu': stu.id, 'exam': exam.id,
                'q': q.id, 'res': res.id}


def _cleanup(app, ids):
    with app.app_context():
        Result.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        ExamAttempt.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        ExamQuestion.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Question.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
        Student.query.filter_by(id=ids['stu']).delete(synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        db.session.commit()


def _student_client(app, ids):
    client = app.test_client()
    with client.session_transaction() as s:
        s['student_id'] = ids['stu']
        s['student_name'] = '解析测试学生'
        s['student_class_id'] = ids['cls']
        s['csrf_token'] = CSRF
    return client


def _analysis_persisted(app, qid):
    with app.app_context():
        return db.session.get(Question, qid).analysis == ANALYSIS


def test_exam_hides_then_shows_analysis_after_collect(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _make_case(app, sfx, mode='exam', is_collected=False)
    try:
        client = _student_client(app, ids)
        html = client.get(f"/result/{ids['res']}").get_data(as_text=True)
        assert ANALYSIS not in html and ANSWER not in html, \
            '考试未收卷时结果页不得泄露答案/解析'
        api = client.get(f"/api/results/{ids['res']}").get_json()
        assert api['success'] is True
        qd = api['data']['questions'][0]
        assert qd['analysis'] is None and qd['answer'] is None
        # 隐藏展示不得把置空值写回题库（否则全卷解析被永久清空）
        assert _analysis_persisted(app, ids['q']), '查看结果把解析写回了题库'

        # 收卷后开放
        with app.app_context():
            exam = db.session.get(Exam, ids['exam'])
            exam.is_collected = True
            exam.collected_at = datetime.now()
            db.session.commit()
        html = client.get(f"/result/{ids['res']}").get_data(as_text=True)
        assert ANALYSIS in html and ANSWER in html
        api = client.get(f"/api/results/{ids['res']}").get_json()
        qd = api['data']['questions'][0]
        assert qd['analysis'] == ANALYSIS
        assert qd['answer'] == ANSWER
        assert _analysis_persisted(app, ids['q'])
    finally:
        _cleanup(app, ids)


def test_practice_shows_solutions_immediately_even_pending(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _make_case(app, sfx, mode='practice', is_collected=False,
                     grading_status='pending_review')
    try:
        client = _student_client(app, ids)
        html = client.get(f"/result/{ids['res']}").get_data(as_text=True)
        assert ANALYSIS in html and ANSWER in html, \
            '练习模式提交后应立即可见答案与解析'
        api = client.get(f"/api/results/{ids['res']}").get_json()
        assert api['success'] is True
        qd = api['data']['questions'][0]
        assert qd['analysis'] == ANALYSIS
        assert qd['answer'] == ANSWER
    finally:
        _cleanup(app, ids)


def test_frontend_result_contracts():
    rv = open('frontend/views/ResultView.js', encoding='utf-8').read()
    qc = open('frontend/components/QuestionCard.js', encoding='utf-8').read()
    tpl = open('templates/result.html', encoding='utf-8').read()
    assert "short_answer: '简答题'" in rv
    assert "short_answer: '简答题'" in qc
    assert "questionType === '简答题'" in qc
    assert 'analysis-text' in tpl and 'question.analysis' in tpl
    # SPA QuestionCard 解析渲染块存在（props.question.analysis）
    assert 'question.analysis' in qc
