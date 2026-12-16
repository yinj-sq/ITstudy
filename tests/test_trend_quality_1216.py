# -*- coding: utf-8 -*-
"""成绩趋势题目质量分析（难度系数 / 区分度）回归（2026-12-16）。

- 难度系数 P = 平均得分率；区分度 D = 高分组−低分组得分率（上下 27%，
  样本 <4 不计算）；支持多档判定标签与综合题小题；
- 趋势页（/admin/trend/<id>）展示难度与区分度徽标。
"""
import json
import uuid
from datetime import datetime

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamAttempt, ExamQuestion, Question,
                        Result, Student, SubQuestion)

CSRF = 'quality-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _setup(app, sfx):
    with app.app_context():
        cls = Class(name=f'__qq_cls_{sfx}')
        db.session.add(cls)
        db.session.flush()
        students = []
        for i in range(1, 5):
            s = Student(name=f'质量学生{i}', student_number=f'__qq_s{i}_{sfx}',
                        student_class=cls.name, class_id=cls.id,
                        has_changed_password=True, is_activated=True)
            s.set_password('pass123456')
            db.session.add(s)
            students.append(s)
        exam = Exam(name=f'__qq_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=60, allow_view_results=True)
        db.session.add(exam)
        db.session.flush()
        q_easy = Question(exam_id=exam.id, question_type='single',
                          content='容易题', options='A.甲|B.乙', answer='A',
                          score=10)
        q_disc = Question(exam_id=exam.id, question_type='single',
                          content='区分题', options='A.甲|B.乙', answer='A',
                          score=10)
        q_comp = Question(exam_id=exam.id, question_type='comprehensive',
                          content='综合题背景', answer='', score=0)
        db.session.add_all([q_easy, q_disc, q_comp])
        db.session.flush()
        sub_disc = SubQuestion(question_id=q_comp.id, question_type='single',
                               content='综合小题', options='A.甲|B.乙',
                               answer='A', score=5, order=1)
        db.session.add(sub_disc)
        db.session.flush()
        # 4 名学生：1/2 号总分高（区分题对），3/4 号总分低（区分题错）
        # 容易题全部答对；区分题仅前两名答对；综合小题仅前两名答对
        for i, stu in enumerate(students, 1):
            high = i <= 2
            scores = {str(q_easy.id): 10, str(q_disc.id): 10 if high else 0,
                      str(q_comp.id): 5 if high else 0,
                      f'sub_{sub_disc.id}': 5 if high else 0}
            answers = {str(q_easy.id): 'A',
                       str(q_disc.id): 'A' if high else 'B'}
            db.session.add(Result(
                student_id=stu.id, exam_id=exam.id, exam_mode='exam',
                answers=json.dumps(answers), scores=json.dumps(scores),
                total_score=sum(scores.values()),
                grading_status='auto_graded',
                submit_time=datetime.now()))
        db.session.commit()
        return {'cls': cls.id, 'stu_ids': [s.id for s in students],
                'exam': exam.id, 'q_easy': q_easy.id,
                'q_disc': q_disc.id, 'q_comp': q_comp.id,
                'sub_disc': sub_disc.id}


def _cleanup(app, ids):
    with app.app_context():
        Result.query.filter(Result.student_id.in_(ids['stu_ids'])).delete(
            synchronize_session=False)
        ExamAttempt.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        ExamQuestion.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        SubQuestion.query.filter_by(question_id=ids['q_comp']).delete(
            synchronize_session=False)
        Question.query.filter(Question.id.in_(
            [ids['q_easy'], ids['q_disc'], ids['q_comp']])).delete(
            synchronize_session=False)
        Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
        Student.query.filter(Student.id.in_(ids['stu_ids'])).delete(
            synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        db.session.commit()


def _admin(app):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(is_admin=True, admin_name='管理员', csrf_token=CSRF)
    return c


def test_finalize_quality_labels():
    from app.blueprints.scores import _finalize_quality
    # 难度分档 + 区分度分档
    stat = {'_samples': [(20, 1.0), (20, 1.0), (10, 0.0), (10, 0.0)]}
    _finalize_quality(stat)
    assert stat['difficulty'] == 0.5 and stat['difficulty_label'] == '较难'
    assert stat['discrimination'] == 1.0
    assert stat['discrimination_label'] == '优秀'
    assert '_samples' not in stat

    # 样本不足 4 人：区分度为 None
    stat2 = {'_samples': [(10, 1.0), (5, 0.0)]}
    _finalize_quality(stat2)
    assert stat2['difficulty'] == 0.5
    assert stat2['discrimination'] is None
    assert stat2['discrimination_label'] == '样本不足'

    stat3 = {'_samples': []}
    _finalize_quality(stat3)
    assert stat3['difficulty'] is None and stat3['discrimination'] is None


def test_trend_page_shows_difficulty_and_discrimination(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        html = _admin(app).get(f"/admin/trend/{ids['exam']}").get_data(as_text=True)
        # 容易题：全部答对 → 难度 1.0 容易；区分度 0.0 需改进
        assert '难度 1.0 · 容易' in html
        assert '区分度 0.0 · 需改进' in html
        # 区分题：一半答对 → 难度 0.5 较难；高分组对低分组错 → 区分度 1.0 优秀
        assert '难度 0.5 · 较难' in html
        assert '区分度 1.0 · 优秀' in html
        # 综合题小题同样具备质量徽标
        assert '难度 0.5' in html
    finally:
        _cleanup(app, ids)
