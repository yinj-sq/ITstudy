# -*- coding: utf-8 -*-
"""站内通知中心回归（2026-12-16）。

- 学生/教师按身份隔离查看通知，未读数接口、单条已读跳转、全部已读；
  跨用户标记已读 404；
- 业务触发：按班发卷通知本班学生、公布成绩通知有成绩学生、作业批改通知学生。
"""
import json
import uuid
from datetime import datetime

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamAttempt, ExamClassAccess, ExamQuestion,
                        Homework, HomeworkSubmission, Notification, Question,
                        Result, Student, Teacher, homework_classes,
                        teacher_class)

CSRF = 'notif-csrf'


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
        cls = Class(name=f'__nt_cls_{sfx}')
        cls2 = Class(name=f'__nt_cls2_{sfx}')
        db.session.add_all([cls, cls2])
        db.session.flush()
        stu = Student(name='通知学生1', student_number=f'__nt_s1_{sfx}',
                      student_class=cls.name, class_id=cls.id,
                      has_changed_password=True, is_activated=True)
        stu2 = Student(name='通知学生2', student_number=f'__nt_s2_{sfx}',
                       student_class=cls2.name, class_id=cls2.id,
                       has_changed_password=True, is_activated=True)
        teacher = Teacher(username=f'__nt_t_{sfx}', display_name='通知教师',
                          grade='高一')
        for s in (stu, stu2):
            s.set_password('pass123456')
        teacher.set_password('pass123456')
        db.session.add_all([stu, stu2, teacher])
        db.session.flush()
        db.session.execute(teacher_class.insert().values(
            teacher_id=teacher.id, class_id=cls.id))

        exam = Exam(name=f'__nt_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=False,
                    duration=60, allow_view_results=False)
        db.session.add(exam)
        db.session.flush()
        q = Question(exam_id=exam.id, question_type='single',
                     content='通知测试题', options='A.甲|B.乙', answer='A',
                     score=10)
        db.session.add(q)
        db.session.flush()
        res = Result(student_id=stu.id, exam_id=exam.id, exam_mode='exam',
                     answers='{}', scores=json.dumps({str(q.id): 10}),
                     total_score=10, grading_status='auto_graded',
                     submit_time=datetime.now())
        db.session.add(res)
        db.session.flush()

        hw = Homework(title=f'__nt_hw_{sfx}', description='d',
                      teacher_id=teacher.id, is_active=True)
        db.session.add(hw)
        db.session.flush()
        db.session.execute(homework_classes.insert().values(
            homework_id=hw.id, class_id=cls.id))
        sub = HomeworkSubmission(homework_id=hw.id, student_id=stu.id,
                                 text_content='作答', status='submitted')
        db.session.add(sub)
        db.session.commit()
        return {'cls': cls.id, 'cls2': cls2.id, 'stu': stu.id,
                'stu2': stu2.id, 'teacher': teacher.id, 'exam': exam.id,
                'q': q.id, 'res': res.id, 'hw': hw.id, 'sub': sub.id}


def _cleanup(app, ids):
    from app.services.notifications import add_notification  # noqa: F401
    with app.app_context():
        Notification.query.filter(
            Notification.user_id.in_([ids['stu'], ids['stu2'],
                                      ids['teacher']])).delete(
            synchronize_session=False)
        HomeworkSubmission.query.filter_by(id=ids['sub']).delete(
            synchronize_session=False)
        db.session.execute(homework_classes.delete().where(
            homework_classes.c.homework_id == ids['hw']))
        Homework.query.filter_by(id=ids['hw']).delete(synchronize_session=False)
        db.session.execute(teacher_class.delete().where(
            teacher_class.c.teacher_id == ids['teacher']))
        ExamClassAccess.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        ExamAttempt.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Result.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        ExamQuestion.query.filter_by(exam_id=ids['exam']).delete(
            synchronize_session=False)
        Question.query.filter_by(id=ids['q']).delete(synchronize_session=False)
        Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
        Teacher.query.filter_by(id=ids['teacher']).delete(
            synchronize_session=False)
        Student.query.filter(Student.id.in_(
            [ids['stu'], ids['stu2']])).delete(synchronize_session=False)
        Class.query.filter(Class.id.in_(
            [ids['cls'], ids['cls2']])).delete(synchronize_session=False)
        db.session.commit()


def _post(client, path, data=None, **headers):
    body = dict(data or {})
    body.setdefault('csrf_token', CSRF)
    hdrs = {'X-CSRFToken': CSRF}
    hdrs.update(headers)
    return client.post(path, data=body, headers=hdrs)


def test_notification_list_unread_and_read_flow(app):
    from app.services.notifications import add_notification
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            n1 = add_notification('student', ids['stu'], 'exam',
                                  '新试卷：数学卷', '请查看', '/exam')
            add_notification('student', ids['stu'], 'grade',
                             '成绩已公布：数学卷', '', f"/result/{ids['res']}")
            other = add_notification('student', ids['stu2'], 'exam',
                                     '他人通知标题', '', '/exam')
            add_notification('teacher', ids['teacher'], 'system',
                             '教师通知标题', '', '')
            db.session.commit()
            n1_id, other_id = n1.id, other.id

        student = _client(app, student_id=ids['stu'], student_name='通知学生1',
                          student_class_id=ids['cls'])
        page = student.get('/notifications')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '新试卷：数学卷' in html and '成绩已公布：数学卷' in html
        assert '他人通知标题' not in html
        assert '未读 2' in html

        unread = student.get('/api/notifications/unread_count').get_json()
        assert unread == {'success': True, 'count': 2}

        # 单条已读：跳转到 link
        resp = _post(student, f'/notifications/read/{n1_id}')
        assert resp.status_code == 302 and resp.headers['Location'].endswith('/exam')
        with app.app_context():
            assert db.session.get(Notification, n1_id).is_read is True
        assert student.get('/api/notifications/unread_count').get_json()['count'] == 1

        # 跨用户标记已读：404 且不改动
        cross = _post(student, f'/notifications/read/{other_id}',
                      X_Requested_With='XMLHttpRequest')
        assert cross.status_code == 404
        with app.app_context():
            assert db.session.get(Notification, other_id).is_read is False

        # 全部已读
        assert _post(student, '/notifications/read-all').status_code == 302
        assert student.get('/api/notifications/unread_count').get_json()['count'] == 0

        # 教师只看到自己的通知
        teacher = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                          teacher_name='通知教师', teacher_mode='edit')
        t_html = teacher.get('/notifications').get_data(as_text=True)
        assert '教师通知标题' in t_html
        assert '新试卷：数学卷' not in t_html
        assert teacher.get(
            '/api/notifications/unread_count').get_json()['count'] == 1

        # 匿名访问被拦截
        anon = _client(app)
        assert anon.get('/notifications').status_code == 302
        assert anon.get('/api/notifications/unread_count').status_code == 401
    finally:
        _cleanup(app, ids)


def test_release_class_creates_exam_notification(app):
    from app.services import exam_access
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            exam = db.session.get(Exam, ids['exam'])
            ok, _msg = exam_access.release_class(exam, ids['cls'], None)
            assert ok is True
            rows = Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='exam').all()
            assert len(rows) == 1
            assert f'__nt_exam_{sfx}' in rows[0].title
            assert rows[0].link == '/exam'
            # 未发放班级的学生无通知
            assert Notification.query.filter_by(
                user_type='student', user_id=ids['stu2']).count() == 0
    finally:
        _cleanup(app, ids)


def test_publish_results_creates_grade_notification(app):
    from app.services.notifications import add_notification  # noqa: F401
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        resp = _post(admin, f"/admin/exams/toggle/{ids['exam']}",
                     {'flag': 'allow_view_results', 'value': 'true'})
        assert resp.status_code == 200 and resp.get_json()['success'] is True
        with app.app_context():
            rows = Notification.query.filter_by(
                user_type='student', user_id=ids['stu'], kind='grade').all()
            assert len(rows) == 1
            assert f'__nt_exam_{sfx}' in rows[0].title
            assert rows[0].link == f"/result/{ids['res']}"
    finally:
        _cleanup(app, ids)


def test_homework_grade_creates_notification(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        teacher = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                          teacher_name='通知教师', teacher_mode='edit')
        resp = _post(teacher,
                     f"/admin/homework/{ids['hw']}/grade/{ids['sub']}",
                     {'grade': 'A', 'feedback': '完成得很好'})
        assert resp.status_code == 302
        with app.app_context():
            rows = Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='homework').all()
            assert len(rows) == 1
            assert f'__nt_hw_{sfx}' in rows[0].title
            assert 'A' in rows[0].body and '完成得很好' in rows[0].body
            assert rows[0].link == '/student/homework'
    finally:
        _cleanup(app, ids)
