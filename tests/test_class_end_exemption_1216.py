# -*- coding: utf-8 -*-
"""下课豁免在考学生 + 开始上课激活课堂会话回归（2026-12-16）。

- 教师下课/切班导致课堂会话停用时，存在未超时开考记录的学生不被清会话
  （答卷与提交不丢失）；交卷后 15 分钟内仍保留会话以便查看结果页；
  超时残留开考记录不豁免；
- 教师点「开始上课」时同步激活该班 ClassroomSession，学生可正常登录/续答。
"""
import uuid
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.extensions import cache, db
from app.models import (Class, ClassroomSession, Exam, ExamAttempt, Log,
                        Resource, Result, Student, Teacher, TeachingSession,
                        teacher_class)

CSRF = 'class-end-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _client(app, **values):
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(values)
        s['csrf_token'] = CSRF
    return client


def _setup(app, sfx):
    with app.app_context():
        cls = Class(name=f'__ce_cls_{sfx}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='下课豁免学生', student_number=f'__ce_s_{sfx}',
                      student_class=cls.name, class_id=cls.id,
                      has_changed_password=True, is_activated=True)
        stu.set_password('pass123456')
        teacher = Teacher(username=f'__ce_t_{sfx}', display_name='下课测试教师',
                          grade='高一')
        teacher.set_password('pass123456')
        res = Resource(title=f'__ce_res_{sfx}', url='', creator_type='teacher',
                       creator_teacher_id=teacher.id,
                       creator_name='下课测试教师')
        exam = Exam(name=f'__ce_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=60, allow_view_results=True)
        db.session.add_all([stu, teacher, res, exam])
        db.session.flush()
        db.session.execute(teacher_class.insert().values(
            teacher_id=teacher.id, class_id=cls.id))
        cs = ClassroomSession(class_id=cls.id, is_active=True)
        db.session.add(cs)
        db.session.commit()
        return {'cls': cls.id, 'stu': stu.id, 'teacher': teacher.id,
                'res': res.id, 'exam': exam.id}


def _cleanup(app, ids):
    with app.app_context():
        Result.query.filter_by(student_id=ids['stu']).delete(
            synchronize_session=False)
        Log.query.filter(Log.user_type == 'student',
                         Log.user_id == ids['stu']).delete(
            synchronize_session=False)
        ExamAttempt.query.filter_by(student_id=ids['stu']).delete(
            synchronize_session=False)
        Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
        TeachingSession.query.filter_by(resource_id=ids['res']).delete(
            synchronize_session=False)
        db.session.execute(teacher_class.delete().where(
            teacher_class.c.teacher_id == ids['teacher']))
        Resource.query.filter_by(id=ids['res']).delete(synchronize_session=False)
        Teacher.query.filter_by(id=ids['teacher']).delete(
            synchronize_session=False)
        ClassroomSession.query.filter_by(class_id=ids['cls']).delete(
            synchronize_session=False)
        Student.query.filter_by(id=ids['stu']).delete(synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        db.session.commit()


def _class_ended(app, ids):
    """模拟教师下课：停用班级课堂会话并清空考勤痕迹与缓存。"""
    from app.blueprints.auth import invalidate_active_class_cache
    with app.app_context():
        ClassroomSession.query.filter_by(class_id=ids['cls']).update(
            {ClassroomSession.is_active: False}, synchronize_session=False)
        Student.query.filter_by(id=ids['stu']).update(
            {Student.login_time: None, Student.last_seen: None,
             Student.ip_address: None}, synchronize_session=False)
        db.session.commit()
    invalidate_active_class_cache()
    cache.clear()


def _student(app, ids):
    return _client(app, student_id=ids['stu'], student_name='下课豁免学生',
                   student_class_id=ids['cls'], classroom_bound=True)


def test_live_exam_student_kept_after_class_end(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            db.session.add(ExamAttempt(student_id=ids['stu'],
                                      exam_id=ids['exam']))
            db.session.commit()
        _class_ended(app, ids)
        client = _student(app, ids)
        resp = client.get('/api/exams')
        assert resp.status_code == 200, '在考学生下课后会话被清理（答卷将丢失）'
        with client.session_transaction() as s:
            assert s.get('student_id') == ids['stu']

        # 交卷后 15 分钟内仍保留会话（保证能看到结果页）
        with app.app_context():
            ExamAttempt.query.filter_by(student_id=ids['stu']).delete(
                synchronize_session=False)
            db.session.add(Result(student_id=ids['stu'], exam_id=ids['exam'],
                                  exam_mode='exam', total_score=10,
                                  submit_time=datetime.now()))
            db.session.commit()
        _class_ended(app, ids)
        resp = client.get('/api/exams')
        assert resp.status_code == 200, '刚交卷学生下课后会话被立即清理'

        # 交卷超过宽限期：不再豁免，会话被清理
        with app.app_context():
            r = Result.query.filter_by(student_id=ids['stu']).one()
            r.submit_time = datetime.now() - timedelta(hours=1)
            db.session.commit()
        _class_ended(app, ids)
        resp = client.get('/api/exams')
        assert resp.status_code == 401
    finally:
        _cleanup(app, ids)


def test_stale_attempt_not_exempt(app):
    from app.services.exam_access import student_exam_session_exempt
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            db.session.add(ExamAttempt(
                student_id=ids['stu'], exam_id=ids['exam'],
                start_time=datetime.now() - timedelta(hours=2)))
            db.session.commit()
            assert student_exam_session_exempt(ids['stu']) is False
    finally:
        _cleanup(app, ids)


def test_start_class_reactivates_classroom_session(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        _class_ended(app, ids)
        with app.app_context():
            assert ClassroomSession.query.filter_by(
                class_id=ids['cls']).one().is_active is False
        teacher = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                          teacher_name='下课测试教师', teacher_mode='edit')
        resp = teacher.post(
            f"/teaching-center/start_class/{ids['res']}",
            data={'csrf_token': CSRF, 'class_id': str(ids['cls'])},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 302
        with app.app_context():
            cs = ClassroomSession.query.filter_by(class_id=ids['cls']).one()
            assert cs.is_active is True, '开始上课未重新激活班级课堂会话'
            assert TeachingSession.query.filter_by(
                resource_id=ids['res'], end_time=None).count() == 1
    finally:
        _cleanup(app, ids)
