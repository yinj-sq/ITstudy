# -*- coding: utf-8 -*-
"""按任教班级发卷/收卷回归：教师权限、学生可见、按班收卷与清理。"""
import uuid

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, ClassroomSession, Exam, ExamAttempt,
                        ExamClassAccess, ExamQuestion, ItBankSubject, Question,
                        Result, Student, Subject, Teacher, teacher_class,
                        teacher_subject)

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
    prefix = f'信息科技·按班测试{suffix}·'
    with app.app_context():
        subject = Subject.query.filter_by(name='信息科技').one()
        added_grant = False
        if not ItBankSubject.query.filter_by(subject_id=subject.id).first():
            db.session.add(ItBankSubject(subject_id=subject.id))
            added_grant = True
        class_a = Class(name=f'__exam_cls_a_{suffix}')
        class_b = Class(name=f'__exam_cls_b_{suffix}')
        teacher = Teacher(username=f'__exam_teacher_{suffix}',
                          display_name='按班测试教师', grade='高一')
        teacher.set_password(uuid.uuid4().hex)
        db.session.add_all([class_a, class_b, teacher])
        db.session.flush()
        db.session.execute(teacher_subject.insert().values(
            teacher_id=teacher.id, subject_id=subject.id))
        db.session.execute(teacher_class.insert().values(
            teacher_id=teacher.id, class_id=class_a.id))
        student_a = Student(name='按班学生A', student_number=f'__exam_a_{suffix}',
                            student_class=class_a.name, class_id=class_a.id,
                            has_changed_password=True)
        student_b = Student(name='按班学生B', student_number=f'__exam_b_{suffix}',
                            student_class=class_b.name, class_id=class_b.id,
                            has_changed_password=True)
        db.session.add_all([student_a, student_b,
                            ClassroomSession(class_id=class_a.id, is_active=True),
                            ClassroomSession(class_id=class_b.id, is_active=True)])
        exam = Exam(name=f'__exam_class_{suffix}', subject_id=subject.id,
                    is_active=True, is_visible=True, is_enabled=False,
                    is_collected=False, allow_view_results=True, duration=60,
                    teacher_id=None)
        db.session.add(exam)
        db.session.flush()
        question = Question(question_type='single', content='测试单选题',
                            options='A.甲|B.乙', answer='B', score=2.0,
                            analysis='__exam_secret_analysis__',
                            is_builtin=True, background=prefix + '#1')
        db.session.add(question)
        db.session.flush()
        db.session.add(ExamQuestion(exam_id=exam.id, question_id=question.id,
                                    position=1))
        db.session.commit()
        ids = dict(teacher=teacher.id, class_a=class_a.id, class_b=class_b.id,
                   student_a=student_a.id, student_b=student_b.id,
                   exam=exam.id, question=question.id, subject=subject.id,
                   added_grant=added_grant)
    try:
        yield ids
    finally:
        with app.app_context():
            ExamClassAccess.query.filter_by(exam_id=ids['exam']).delete()
            ExamAttempt.query.filter_by(exam_id=ids['exam']).delete()
            Result.query.filter_by(exam_id=ids['exam']).delete()
            ExamQuestion.query.filter_by(exam_id=ids['exam']).delete()
            Question.query.filter_by(id=ids['question']).delete()
            Exam.query.filter_by(id=ids['exam']).delete()
            db.session.execute(teacher_subject.delete().where(
                teacher_subject.c.teacher_id == ids['teacher']))
            db.session.execute(teacher_class.delete().where(
                teacher_class.c.teacher_id == ids['teacher']))
            Teacher.query.filter_by(id=ids['teacher']).delete()
            ClassroomSession.query.filter(
                ClassroomSession.class_id.in_(
                    [ids['class_a'], ids['class_b']])).delete(
                synchronize_session=False)
            Student.query.filter(Student.id.in_(
                [ids['student_a'], ids['student_b']])).delete(
                synchronize_session=False)
            Class.query.filter(Class.id.in_(
                [ids['class_a'], ids['class_b']])).delete(
                synchronize_session=False)
            if ids['added_grant']:
                ItBankSubject.query.filter_by(
                    subject_id=ids['subject']).delete()
            db.session.commit()


def _teacher_client(app, teacher_id, mode='edit'):
    return _client(app, is_teacher=True, teacher_id=teacher_id,
                   teacher_name='按班测试教师', teacher_mode=mode)


def _student_client(app, student_id, class_id):
    return _client(app, student_id=student_id, student_name='按班学生',
                   student_class_id=class_id)


def test_table_and_release_visibility(app, env):
    from sqlalchemy import inspect
    with app.app_context():
        assert inspect(db.engine).has_table('exam_class_access')
    teacher = _teacher_client(app, env['teacher'])
    student_a = _student_client(app, env['student_a'], env['class_a'])
    student_b = _student_client(app, env['student_b'], env['class_b'])
    deliver = teacher.get(
        f"/teacher/it-bank/exams/{env['exam']}/deliver")
    assert deliver.status_code == 200
    deliver_html = deliver.get_data(as_text=True)
    assert '未发卷' in deliver_html
    # 未发卷是浅色徽标，必须带 text-dark，否则白字浅底不可见
    assert 'badge bg-light text-dark border' in deliver_html
    # 每个任教班同时显示发卷、收卷两个按钮（当前不可执行的置灰）
    assert deliver_html.count('发卷</button>') == 1
    assert deliver_html.count('收卷</button>') == 1
    assert _post(teacher, f"/teacher/it-bank/exams/{env['exam']}/release",
                 {'class_id': env['class_a']}).status_code == 302
    with app.app_context():
        row = ExamClassAccess.query.filter_by(
            exam_id=env['exam'], class_id=env['class_a']).one()
        assert row.released_at is not None and row.collected_at is None
    page_a = student_a.get('/exam').get_data(as_text=True)
    page_b = student_b.get('/exam').get_data(as_text=True)
    assert '__exam_class_' in page_a
    assert '__exam_class_' not in page_b
    assert student_a.get(f"/online_exam/{env['exam']}").status_code == 200
    assert student_b.get(f"/online_exam/{env['exam']}").status_code == 302
    api_a = student_a.get('/api/exams').get_json()['data']
    api_b = student_b.get('/api/exams').get_json()['data']
    assert any(e['id'] == env['exam'] for e in api_a)
    assert not any(e['id'] == env['exam'] for e in api_b)


def test_export_options_and_no_answer_leak(app, env):
    teacher = _teacher_client(app, env['teacher'])
    base = f"/teacher/it-bank/exams/{env['exam']}/export"
    hidden = teacher.get(base + '?fmt=md&answers=0&analysis=0')
    assert hidden.status_code == 200
    hidden_text = hidden.get_data(as_text=True)
    assert '答案：' not in hidden_text
    assert '解析：' not in hidden_text
    assert '__exam_secret_analysis__' not in hidden_text
    shown = teacher.get(base + '?fmt=md&answers=1&analysis=1')
    shown_text = shown.get_data(as_text=True)
    assert '答案：B' in shown_text
    assert '解析：' in shown_text
    assert '__exam_secret_analysis__' in shown_text
    # 不带参数时沿用试卷卷面设置（默认包含答案与解析）
    default_text = teacher.get(base + '?fmt=md').get_data(as_text=True)
    assert '答案：B' in default_text

    student_a = _student_client(app, env['student_a'], env['class_a'])
    _post(teacher, f"/teacher/it-bank/exams/{env['exam']}/release",
          {'class_id': env['class_a']})
    page = student_a.get(f"/online_exam/{env['exam']}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert '__exam_secret_analysis__' not in html
    assert '答案：B' not in html
    data = student_a.get(f"/api/exams/{env['exam']}").get_json()['data']
    assert all(q['answer'] is None for q in data['questions'])
    assert all(sub['answer'] is None for q in data['questions']
               for sub in q['sub_questions'])
    teacher_page = teacher.get(
        f"/teacher/it-bank/exams/{env['exam']}/view?answers=0&analysis=0")
    assert teacher_page.status_code == 200
    assert '查看答案与解析' not in teacher_page.get_data(as_text=True)


def test_per_class_collect_and_submit(app, env):
    teacher = _teacher_client(app, env['teacher'])
    student_a = _student_client(app, env['student_a'], env['class_a'])
    student_b = _student_client(app, env['student_b'], env['class_b'])
    _post(teacher, f"/teacher/it-bank/exams/{env['exam']}/release",
          {'class_id': env['class_a']})
    assert student_a.get(f"/online_exam/{env['exam']}").status_code == 200
    assert student_a.get(
        f"/exam/{env['exam']}/status").get_json()['is_collected'] is False
    assert _post(teacher, f"/teacher/it-bank/exams/{env['exam']}/collect",
                 {'class_id': env['class_a']}).status_code == 302
    assert student_a.get(
        f"/exam/{env['exam']}/status").get_json()['is_collected'] is True
    # B 班未发卷，状态端点不可探测
    assert student_b.get(f"/exam/{env['exam']}/status").status_code == 403
    resp = student_a.post(
        f"/submit_exam/{env['exam']}",
        json={str(env['question']): 'B'},
        headers={'X-CSRFToken': CSRF})
    assert resp.status_code == 200, resp.data
    with app.app_context():
        result = Result.query.filter_by(
            exam_id=env['exam'], student_id=env['student_a']).one()
        assert result.total_score == 2.0


def test_teacher_permissions(app, env):
    teacher = _teacher_client(app, env['teacher'])
    # 非任教班级
    assert _post(teacher, f"/teacher/it-bank/exams/{env['exam']}/release",
                 {'class_id': env['class_b']}).status_code == 403
    # 只读模式
    readonly = _teacher_client(app, env['teacher'], mode='readonly')
    assert readonly.get(
        f"/teacher/it-bank/exams/{env['exam']}/deliver").status_code == 302


def test_admin_global_collect_blocks_teacher(app, env):
    teacher = _teacher_client(app, env['teacher'])
    admin = _client(app, is_admin=True, admin_name='测试管理员')
    _post(teacher, f"/teacher/it-bank/exams/{env['exam']}/release",
          {'class_id': env['class_a']})
    resp = _post(admin, f"/admin/exams/toggle/{env['exam']}",
                 {'flag': 'is_collected', 'value': 'true'})
    assert resp.status_code == 200
    with app.app_context():
        exam = db.session.get(Exam, env['exam'])
        assert exam.is_collected is True
    student_a = _student_client(app, env['student_a'], env['class_a'])
    assert student_a.get(
        f"/exam/{env['exam']}/status").get_json()['is_collected'] is True
    # 全局收卷后教师再发卷/收卷被拒，且不新增/修改 access
    assert _post(teacher, f"/teacher/it-bank/exams/{env['exam']}/release",
                 {'class_id': env['class_a']}).status_code == 302
    with app.app_context():
        row = ExamClassAccess.query.filter_by(
            exam_id=env['exam'], class_id=env['class_a']).one()
        assert row.collected_at is None
