# -*- coding: utf-8 -*-
"""考试模式成绩唯一约束（v26 部分唯一索引）与并发提交回归（2026-12-16）。

- Result 增加 exam_mode：exam 模式同一学生同一试卷只允许一条成绩
  （数据库部分唯一索引兜底并发双提交），practice 允许多条；
- 并发同时提交考试：全部请求得到正常响应（成功/已提交），最终仅一条成绩；
- 在线提交写入的 Result.exam_mode 与试卷模式一致。
"""
import threading
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamAttempt, Log, Question, Result,
                        Student)

CSRF = 'exam-unique-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _setup(app, suffix, mode='exam'):
    with app.app_context():
        cls = Class(name=f'__ur_cls_{suffix}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='唯一约束学生', student_number=f'__ur_s_{suffix}',
                      student_class=cls.name, class_id=cls.id,
                      has_changed_password=True, is_activated=True)
        stu.set_password('pass123456')
        db.session.add(stu)
        exam = Exam(name=f'__ur_exam_{suffix}', exam_mode=mode,
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=None, allow_view_results=True)
        db.session.add(exam)
        db.session.commit()
        return cls.id, stu.id, exam.id


def _cleanup(app, class_id, stu_id, exam_id):
    with app.app_context():
        Result.query.filter_by(exam_id=exam_id).delete(synchronize_session=False)
        Log.query.filter(Log.user_type == 'student',
                         Log.user_id == stu_id).delete(synchronize_session=False)
        ExamAttempt.query.filter_by(exam_id=exam_id).delete(synchronize_session=False)
        Question.query.filter_by(exam_id=exam_id).delete(synchronize_session=False)
        Exam.query.filter_by(id=exam_id).delete(synchronize_session=False)
        Student.query.filter_by(id=stu_id).delete(synchronize_session=False)
        Class.query.filter_by(id=class_id).delete(synchronize_session=False)
        db.session.commit()


def test_partial_unique_index_enforced(app):
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id, exam_id = _setup(app, sfx, mode='exam')
    with app.app_context():
        practice = Exam(name=f'__ur_exam_{sfx}_p', exam_mode='practice',
                        is_active=True, is_visible=True, is_enabled=True,
                        duration=None, allow_view_results=True)
        db.session.add(practice)
        db.session.commit()
        practice_id = practice.id
    try:
        with app.app_context():
            idx = db.session.execute(db.text(
                "SELECT indexdef FROM pg_indexes WHERE indexname = "
                "'uq_result_student_exam_exam'")).scalar()
            assert idx, '部分唯一索引 uq_result_student_exam_exam 不存在'
            assert 'UNIQUE' in idx.upper() and "exam_mode" in idx

            db.session.add(Result(student_id=stu_id, exam_id=exam_id,
                                  exam_mode='exam', total_score=60))
            db.session.commit()
            # 考试模式第二条 → 数据库拒绝
            db.session.add(Result(student_id=stu_id, exam_id=exam_id,
                                  exam_mode='exam', total_score=70))
            with pytest.raises(IntegrityError):
                db.session.commit()
            db.session.rollback()
            assert Result.query.filter_by(
                exam_id=exam_id, student_id=stu_id).count() == 1

            # 练习模式同一人同一卷多条成绩允许
            for score in (10, 20):
                db.session.add(Result(student_id=stu_id, exam_id=practice_id,
                                      exam_mode='practice', total_score=score))
            db.session.commit()
            assert Result.query.filter_by(
                exam_id=practice_id, student_id=stu_id).count() == 2
    finally:
        with app.app_context():
            Result.query.filter(
                Result.exam_id.in_([exam_id, practice_id])).delete(
                synchronize_session=False)
            Exam.query.filter_by(id=practice_id).delete(synchronize_session=False)
            db.session.commit()
        _cleanup(app, class_id, stu_id, exam_id)


def test_concurrent_exam_submit_writes_single_result(app):
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id, exam_id = _setup(app, sfx, mode='exam')
    with app.app_context():
        db.session.add(ExamAttempt(student_id=stu_id, exam_id=exam_id))
        db.session.commit()
    try:
        n = 4
        barrier = threading.Barrier(n)
        results = [None] * n

        def worker(i):
            client = app.test_client()
            with client.session_transaction() as s:
                s['student_id'] = stu_id
                s['student_name'] = '唯一约束学生'
                s['student_class_id'] = class_id
                s['csrf_token'] = CSRF
            barrier.wait(timeout=10)
            try:
                resp = client.post(
                    f'/submit_exam/{exam_id}', json={},
                    headers={'X-CSRFToken': CSRF})
                results[i] = (resp.status_code, resp.get_json() or {})
            except Exception as exc:  # noqa: BLE001 — 记录线程异常供断言
                results[i] = ('EXC', str(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        for i, r in enumerate(results):
            assert isinstance(r, tuple) and r[0] == 200, f'线程{i} 响应异常: {r}'
            body = r[1]
            assert body.get('success') is True, f'线程{i} 提交失败: {body}'
        with app.app_context():
            rows = Result.query.filter_by(
                exam_id=exam_id, student_id=stu_id).all()
            assert len(rows) == 1, f'并发提交产生了 {len(rows)} 条成绩'
            assert rows[0].exam_mode == 'exam'
            assert ExamAttempt.query.filter_by(
                student_id=stu_id, exam_id=exam_id).count() == 0
    finally:
        _cleanup(app, class_id, stu_id, exam_id)


def test_practice_submit_records_practice_mode(app):
    sfx = uuid.uuid4().hex[:8]
    class_id, stu_id, exam_id = _setup(app, sfx, mode='practice')
    try:
        client = app.test_client()
        with client.session_transaction() as s:
            s['student_id'] = stu_id
            s['student_name'] = '唯一约束学生'
            s['student_class_id'] = class_id
            s['csrf_token'] = CSRF
        for _ in range(2):
            with app.app_context():
                db.session.add(ExamAttempt(student_id=stu_id, exam_id=exam_id))
                db.session.commit()
            resp = client.post(f'/submit_exam/{exam_id}', json={},
                               headers={'X-CSRFToken': CSRF})
            assert resp.status_code == 200, resp.get_data(as_text=True)[:200]
        with app.app_context():
            rows = Result.query.filter_by(
                exam_id=exam_id, student_id=stu_id).all()
            assert len(rows) == 2
            assert all(r.exam_mode == 'practice' for r in rows)
    finally:
        _cleanup(app, class_id, stu_id, exam_id)
