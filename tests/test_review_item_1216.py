# -*- coding: utf-8 -*-
"""错题复习持久化表 review_item 回归（2026-12-16）。"""
from datetime import datetime, timedelta
import json
import uuid

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamQuestion, Question, Result,
                        ReviewItem, Student)

CSRF = 'review-item-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


def test_review_item_sync_due_and_redo_updates(app):
    from app.services import wrong_questions as wq
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__ri_cls_{sfx}')
        stu = Student(name='复习学生', student_number=f'__ri_s_{sfx}',
                      student_class=cls.name, has_changed_password=True,
                      is_activated=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, stu])
        db.session.flush()
        stu.class_id = cls.id
        exam = Exam(name=f'__ri_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True, is_collected=True,
                    duration=60, allow_view_results=True)
        db.session.add(exam)
        db.session.flush()
        q = Question(exam_id=exam.id, question_type='single',
                     content='复习错题内容', options='A.甲|B.乙',
                     answer='A', score=10)
        db.session.add(q)
        db.session.flush()
        last_wrong = datetime.now() - timedelta(hours=2)
        db.session.add(Result(
            student_id=stu.id, exam_id=exam.id, exam_mode='exam',
            answers='{}', scores=json.dumps({str(q.id): 0}),
            total_score=0, grading_status='auto_graded',
            submit_time=last_wrong))
        db.session.commit()
        ids = {'cls': cls.id, 'stu': stu.id, 'exam': exam.id, 'q': q.id,
               'last_wrong': last_wrong}
    try:
        key = f"q_{ids['q']}"
        with app.app_context():
            review_map = wq.sync_review_items(ids['stu'])
            row = review_map[key]
            assert row.wrong_count == 1 and row.interval_days == 1
            assert row.next_review_at == ids['last_wrong'] + timedelta(days=1)
            # 未到期 → 不进入今日待复习
            due, _ = wq.sync_and_due_review_items(
                ids['stu'], now=ids['last_wrong'] + timedelta(hours=12))
            assert due == []
            # 超过 1 天间隔 → 到期
            due_time = ids['last_wrong'] + timedelta(days=2)
            due, _ = wq.sync_and_due_review_items(ids['stu'], now=due_time)
            assert len(due) == 1 and due[0]['key'] == key
            assert due[0]['next_review_at'] is not None
            # 答对：间隔 1→3 天，下次复习时间顺延
            row = wq.record_review_result(ids['stu'], key, True, now=due_time)
            assert row.interval_days == 3
            assert row.next_review_at == due_time + timedelta(days=3)
            assert row.last_reviewed_at == due_time
            # 再次同步相同错题不覆盖已推进的复习计划
            wq.sync_review_items(ids['stu'])
            row = ReviewItem.query.filter_by(
                student_id=ids['stu'], item_key=key).one()
            assert row.interval_days == 3
            assert row.next_review_at == due_time + timedelta(days=3)
            # 答错：间隔重置为 1 天
            row = wq.record_review_result(
                ids['stu'], key, False, now=due_time + timedelta(hours=1))
            assert row.interval_days == 1
            assert row.next_review_at == due_time + timedelta(days=1, hours=1)

        # HTTP 访问错题本会写入持久化复习计划；重做答对会推进计划
        client = app.test_client()
        with client.session_transaction() as s:
            s['student_id'] = ids['stu']
            s['student_name'] = '复习学生'
            s['csrf_token'] = CSRF
        page = client.get('/student/wrong-questions')
        assert page.status_code == 200
        assert '下次复习' in page.get_data(as_text=True)
        with app.app_context():
            row = ReviewItem.query.filter_by(
                student_id=ids['stu'], item_key=key).one()
            row.interval_days = 1
            row.next_review_at = datetime.now() - timedelta(days=1)
            db.session.commit()
        resp = client.post(
            f'/student/wrong-questions/redo/{key}',
            data={'csrf_token': CSRF, 'answer': 'A'},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200
        with app.app_context():
            row = ReviewItem.query.filter_by(
                student_id=ids['stu'], item_key=key).one()
            assert row.interval_days == 3
            assert row.last_reviewed_at is not None
    finally:
        with app.app_context():
            ReviewItem.query.filter_by(student_id=ids['stu']).delete(
                synchronize_session=False)
            Result.query.filter_by(student_id=ids['stu']).delete(
                synchronize_session=False)
            ExamQuestion.query.filter_by(exam_id=ids['exam']).delete(
                synchronize_session=False)
            Question.query.filter_by(id=ids['q']).delete(
                synchronize_session=False)
            Exam.query.filter_by(id=ids['exam']).delete(
                synchronize_session=False)
            Student.query.filter_by(id=ids['stu']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
            db.session.commit()
