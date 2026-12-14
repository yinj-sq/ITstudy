# -*- coding: utf-8 -*-
"""考试/练习模式、收卷窗口、趋势中心与 Python 模板回归（2026-12-10）。"""
import io
import uuid
import zipfile
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, ClassroomSession, Exam, ExamAttempt,
                        ExamClassAccess, ExamQuestion, ItBankSubject, Question,
                        Result, Student, Subject, Teacher, teacher_class,
                        teacher_subject)
from app.services import exam_access

CSRF = 't'


@pytest.fixture(scope='module')
def app():
    application = create_app()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


def _client(app, **values):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(csrf_token=CSRF, **values)
    return client


def _post(client, path, data=None):
    data = dict(data or {})
    data['csrf_token'] = CSRF
    return client.post(path, data=data, headers={'X-CSRFToken': CSRF})


@pytest.fixture()
def env(app):
    suffix = uuid.uuid4().hex[:8]
    with app.app_context():
        subject = Subject.query.filter_by(name='信息科技').first()
        if not subject:
            subject = Subject(name='信息科技', sort_order=80)
            db.session.add(subject)
            db.session.flush()
        added_grant = False
        if not ItBankSubject.query.filter_by(subject_id=subject.id).first():
            db.session.add(ItBankSubject(subject_id=subject.id))
            added_grant = True
        cls_a = Class(name=f'__pm_a_{suffix}')
        cls_b = Class(name=f'__pm_b_{suffix}')
        teacher = Teacher(username=f'__pm_t_{suffix}',
                          display_name='练习测试教师', grade='高一')
        teacher.set_password(uuid.uuid4().hex)
        other = Teacher(username=f'__pm_o_{suffix}',
                        display_name='其他教师', grade='高一')
        other.set_password(uuid.uuid4().hex)
        db.session.add_all([cls_a, cls_b, teacher, other])
        db.session.flush()
        for t in (teacher, other):
            db.session.execute(teacher_subject.insert().values(
                teacher_id=t.id, subject_id=subject.id))
        db.session.execute(teacher_class.insert().values(
            teacher_id=teacher.id, class_id=cls_a.id))
        stu_a = Student(name='练习学生A', student_number=f'__pm_sa_{suffix}',
                        student_class=cls_a.name, class_id=cls_a.id,
                        has_changed_password=True)
        stu_b = Student(name='练习学生B', student_number=f'__pm_sb_{suffix}',
                        student_class=cls_b.name, class_id=cls_b.id,
                        has_changed_password=True)
        db.session.add_all([stu_a, stu_b,
                            ClassroomSession(class_id=cls_a.id, is_active=True),
                            ClassroomSession(class_id=cls_b.id, is_active=True)])
        db.session.commit()
        ids = dict(teacher=teacher.id, other=other.id, cls_a=cls_a.id,
                   cls_b=cls_b.id, stu_a=stu_a.id, stu_b=stu_b.id,
                   subject=subject.id, added_grant=added_grant)
    try:
        yield ids
    finally:
        with app.app_context():
            exam_ids = [eid for (eid,) in db.session.query(Exam.id).filter(
                Exam.teacher_id.in_([ids['teacher'], ids['other']]))]
            if exam_ids:
                ExamClassAccess.query.filter(
                    ExamClassAccess.exam_id.in_(exam_ids)).delete(
                        synchronize_session=False)
                ExamAttempt.query.filter(
                    ExamAttempt.exam_id.in_(exam_ids)).delete(
                        synchronize_session=False)
                ExamQuestion.query.filter(
                    ExamQuestion.exam_id.in_(exam_ids)).delete(
                        synchronize_session=False)
                Result.query.filter(Result.exam_id.in_(exam_ids)).delete(
                    synchronize_session=False)
                Question.query.filter(Question.exam_id.in_(exam_ids)).delete(
                    synchronize_session=False)
                Exam.query.filter(Exam.id.in_(exam_ids)).delete(
                    synchronize_session=False)
            db.session.execute(teacher_class.delete().where(
                teacher_class.c.teacher_id.in_([ids['teacher'], ids['other']])))
            db.session.execute(teacher_subject.delete().where(
                teacher_subject.c.teacher_id.in_([ids['teacher'], ids['other']])))
            Teacher.query.filter(Teacher.id.in_([ids['teacher'], ids['other']])).delete(
                synchronize_session=False)
            ClassroomSession.query.filter(
                ClassroomSession.class_id.in_([ids['cls_a'], ids['cls_b']])).delete(
                    synchronize_session=False)
            Student.query.filter(Student.id.in_([ids['stu_a'], ids['stu_b']])).delete(
                synchronize_session=False)
            Class.query.filter(Class.id.in_([ids['cls_a'], ids['cls_b']])).delete(
                synchronize_session=False)
            if ids['added_grant']:
                ItBankSubject.query.filter_by(subject_id=ids['subject']).delete()
            db.session.commit()


def _create_exam(app, env, name, mode):
    with app.app_context():
        exam = Exam(name=name, subject_id=env['subject'],
                    teacher_id=env['teacher'], exam_mode=mode,
                    is_active=True, is_visible=True, is_enabled=False,
                    is_collected=False, allow_view_results=True,
                    duration=60 if mode == 'exam' else None)
        db.session.add(exam)
        db.session.flush()
        question = Question(exam_id=exam.id, question_type='single',
                            content=f'{name}题目', options='A.甲|B.乙',
                            answer='A', score=10)
        db.session.add(question)
        db.session.commit()
        eid, qid = exam.id, question.id
        exam_access.release_class(db.session.get(Exam, eid), env['cls_a'],
                                  env['teacher'])
    return eid, qid


def test_practice_repeat_submit_and_collect(app, env):
    name = f'__pm_practice_{uuid.uuid4().hex[:6]}'
    eid, qid = _create_exam(app, env, name, 'practice')
    stu = _client(app, student_id=env['stu_a'],
                  student_name='练习学生A',
                  student_class_id=env['cls_a'])
    first = stu.get(f'/online_exam/{eid}')
    assert first.status_code == 200
    for expected in (1, 2):
        if expected > 1:
            # 每次练习都要重新进入页面建立新的 attempt
            assert stu.get(f'/online_exam/{eid}').status_code == 200
        r = stu.post(f'/submit_exam/{eid}', json={str(qid): 'A'},
                     headers={'X-CSRFToken': CSRF})
        assert r.status_code == 200, r.data
        with app.app_context():
            assert Result.query.filter_by(
                exam_id=eid, student_id=env['stu_a']).count() == expected
    teacher = _client(app, is_teacher=True, teacher_id=env['teacher'],
                      teacher_name='练习测试教师', teacher_mode='edit')
    assert _post(teacher, f'/teacher/it-bank/exams/{eid}/collect',
                 {'class_id': env['cls_a']}).status_code == 302
    # 收卷后不能再开始练习
    assert stu.get(f'/online_exam/{eid}').status_code == 302
    r = stu.post(f'/submit_exam/{eid}', json={str(qid): 'A'},
                 headers={'X-CSRFToken': CSRF})
    assert r.status_code == 403
    # 练习趋势可访问
    trend = teacher.get(f'/teacher/trend/{eid}')
    assert trend.status_code == 200
    trend_html = trend.get_data(as_text=True)
    assert '练习趋势' in trend_html
    assert '单题进步' in trend_html and '总分趋势' in trend_html
    with app.app_context():
        assert Result.query.filter_by(exam_id=eid).count() == 2


def test_exam_single_submit_and_collect_window(app, env):
    name = f'__pm_exam_{uuid.uuid4().hex[:6]}'
    eid, qid = _create_exam(app, env, name, 'exam')
    stu = _client(app, student_id=env['stu_a'],
                  student_name='练习学生A',
                  student_class_id=env['cls_a'])
    assert stu.get(f'/online_exam/{eid}').status_code == 200
    r = stu.post(f'/submit_exam/{eid}', json={str(qid): 'A'},
                 headers={'X-CSRFToken': CSRF})
    assert r.status_code == 200
    r2 = stu.post(f'/submit_exam/{eid}', json={str(qid): 'B'},
                  headers={'X-CSRFToken': CSRF})
    assert r2.status_code == 200 and r2.get_json().get('already_submitted')
    # 另建一个未交卷学生：收卷窗口内允许，超时拒绝
    stu_b = _client(app, student_id=env['stu_b'],
                    student_name='练习学生B',
                    student_class_id=env['cls_b'])
    with app.app_context():
        exam = db.session.get(Exam, eid)
        exam_access.release_class(exam, env['cls_b'], env['teacher'])
        db.session.add(ExamAttempt(
            student_id=env['stu_b'], exam_id=eid,
            start_time=datetime.now() - timedelta(minutes=1)))
        access = ExamClassAccess.query.filter_by(
            exam_id=eid, class_id=env['cls_b']).one()
        access.collected_at = datetime.now() - timedelta(seconds=30)
        db.session.commit()
    r = stu_b.post(f'/submit_exam/{eid}', json={str(qid): 'A'},
                   headers={'X-CSRFToken': CSRF})
    assert r.status_code == 403
    with app.app_context():
        access = ExamClassAccess.query.filter_by(
            exam_id=eid, class_id=env['cls_b']).one()
        access.collected_at = datetime.now()
        db.session.commit()
    r = stu_b.post(f'/submit_exam/{eid}', json={str(qid): 'A'},
                   headers={'X-CSRFToken': CSRF})
    assert r.status_code == 200 and r.get_json().get('success')


def test_trend_hub_ownership(app, env):
    name = f'__pm_hub_{uuid.uuid4().hex[:6]}'
    eid, _ = _create_exam(app, env, name, 'practice')
    owner = _client(app, is_teacher=True, teacher_id=env['teacher'],
                    teacher_name='练习测试教师', teacher_mode='edit')
    other = _client(app, is_teacher=True, teacher_id=env['other'],
                    teacher_name='其他教师', teacher_mode='edit')
    assert owner.get('/teacher/trends').status_code == 200
    assert name in owner.get('/teacher/trends').get_data(as_text=True)
    assert other.get('/teacher/trends').status_code == 200
    assert name not in other.get('/teacher/trends').get_data(as_text=True)
    assert other.get(f'/teacher/trend/{eid}').status_code == 403
    admin = _client(app, is_admin=True, admin_name='趋势管理员')
    assert admin.get('/admin/trends').status_code == 200
    assert admin.get(f'/admin/trend/{eid}').status_code == 200


def test_python_fill_template_downloads(app):
    admin = _client(app, is_admin=True, admin_name='模板管理员')
    json_resp = admin.get('/admin/tools/import-python-fill/template.json')
    assert json_resp.status_code == 200
    text = json_resp.get_data(as_text=True)
    assert '"blank_count"' in text and '"answers"' in text
    zip_resp = admin.get('/admin/tools/import-python-fill/template.zip')
    assert zip_resp.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(zip_resp.data))
    names = set(zf.namelist())
    assert {'README.txt', 'python_fill_review.json',
            '第1题/question1.py'} <= names
