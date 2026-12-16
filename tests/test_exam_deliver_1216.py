# -*- coding: utf-8 -*-
"""普通试卷按班发卷/收卷（管理员与教师通用入口）回归（2026-12-16）。

- 管理员可在 /admin/exams/<id>/deliver 查看全部班级并发/收任意班级；
  练习卷按班发放后，仅该班学生可见/可作答；
- 教师通用入口 /teacher/exams/<id>/deliver 适用于所有可管理试卷
  （本人创建或按学科共享），只能操作任教班级，非任教班 403；
- 管理端 SSR/SPA 试卷列表与高考题库教师页均露出入口。
"""
import uuid

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamAttempt, ExamClassAccess, ExamQuestion,
                        Question, Result, Student, Subject, Teacher,
                        teacher_class, teacher_subject)

CSRF = 'deliver-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


@pytest.fixture()
def env(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        subject = Subject(name=f'__dlv_sub_{sfx}')
        cls_a = Class(name=f'__dlv_cls_a_{sfx}')
        cls_b = Class(name=f'__dlv_cls_b_{sfx}')
        teacher = Teacher(username=f'__dlv_t_{sfx}', display_name='收发测试教师',
                          grade='高一')
        teacher.set_password(uuid.uuid4().hex)
        teacher2 = Teacher(username=f'__dlv_t2_{sfx}', display_name='其他教师',
                           grade='高一')
        teacher2.set_password(uuid.uuid4().hex)
        db.session.add_all([subject, cls_a, cls_b, teacher, teacher2])
        db.session.flush()
        db.session.execute(teacher_subject.insert().values(
            teacher_id=teacher.id, subject_id=subject.id))
        db.session.execute(teacher_class.insert().values(
            teacher_id=teacher.id, class_id=cls_a.id))
        stu_a = Student(name='发放学生A', student_number=f'__dlv_a_{sfx}',
                        student_class=cls_a.name, class_id=cls_a.id,
                        has_changed_password=True, is_activated=True)
        stu_b = Student(name='发放学生B', student_number=f'__dlv_b_{sfx}',
                        student_class=cls_b.name, class_id=cls_b.id,
                        has_changed_password=True, is_activated=True)
        for s in (stu_a, stu_b):
            s.set_password('pass123456')
        practice = Exam(name=f'__dlv_practice_{sfx}', exam_mode='practice',
                        subject_id=subject.id, is_active=True, is_visible=True,
                        is_enabled=False, duration=None,
                        allow_view_results=True)
        exam = Exam(name=f'__dlv_exam_{sfx}', exam_mode='exam',
                    subject_id=subject.id, is_active=True, is_visible=True,
                    is_enabled=False, duration=60, allow_view_results=True)
        t_exam = Exam(name=f'__dlv_teacher_exam_{sfx}', exam_mode='exam',
                      subject_id=subject.id, teacher_id=teacher.id,
                      is_active=True, is_visible=True, is_enabled=False,
                      duration=60, allow_view_results=True)
        db.session.add_all([stu_a, stu_b, practice, exam, t_exam])
        db.session.flush()
        other_exam = Exam(name=f'__dlv_other_{sfx}', exam_mode='exam',
                          subject_id=subject.id, teacher_id=teacher2.id,
                          is_active=True, is_visible=True, is_enabled=False,
                          duration=60, allow_view_results=True)
        q = Question(question_type='single', content='测试题',
                     options='A.甲|B.乙', answer='A', score=10)
        db.session.add_all([other_exam, q])
        db.session.flush()
        db.session.add(ExamQuestion(exam_id=practice.id, question_id=q.id,
                                    position=1))
        db.session.commit()
        ids = dict(subject=subject.id, cls_a=cls_a.id, cls_b=cls_b.id,
                   teacher=teacher.id, teacher2=teacher2.id,
                   stu_a=stu_a.id, stu_b=stu_b.id,
                   practice=practice.id, exam=exam.id, t_exam=t_exam.id,
                   other_exam=other_exam.id, question=q.id)
    try:
        yield ids
    finally:
        with app.app_context():
            exam_ids = [ids['practice'], ids['exam'], ids['t_exam'],
                        ids['other_exam']]
            ExamClassAccess.query.filter(
                ExamClassAccess.exam_id.in_(exam_ids)).delete(
                synchronize_session=False)
            ExamAttempt.query.filter(
                ExamAttempt.exam_id.in_(exam_ids)).delete(
                synchronize_session=False)
            Result.query.filter(Result.exam_id.in_(exam_ids)).delete(
                synchronize_session=False)
            ExamQuestion.query.filter(
                ExamQuestion.exam_id.in_(exam_ids)).delete(
                synchronize_session=False)
            Question.query.filter_by(id=ids['question']).delete(
                synchronize_session=False)
            Exam.query.filter(Exam.id.in_(exam_ids)).delete(
                synchronize_session=False)
            for tid in (ids['teacher'], ids['teacher2']):
                db.session.execute(teacher_subject.delete().where(
                    teacher_subject.c.teacher_id == tid))
                db.session.execute(teacher_class.delete().where(
                    teacher_class.c.teacher_id == tid))
            Teacher.query.filter(Teacher.id.in_(
                [ids['teacher'], ids['teacher2']])).delete(
                synchronize_session=False)
            Student.query.filter(Student.id.in_(
                [ids['stu_a'], ids['stu_b']])).delete(
                synchronize_session=False)
            Class.query.filter(Class.id.in_(
                [ids['cls_a'], ids['cls_b']])).delete(
                synchronize_session=False)
            Subject.query.filter_by(id=ids['subject']).delete(
                synchronize_session=False)
            db.session.commit()


def _client(app, **values):
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(values)
        s['csrf_token'] = CSRF
    return client


def _post(client, path, data):
    body = dict(data)
    body['csrf_token'] = CSRF
    return client.post(path, data=body, headers={'X-CSRFToken': CSRF})


def test_admin_deliver_practice_to_single_class(app, env):
    with app.app_context():
        admin = _client(app, is_admin=True, admin_name='管理员')
        page = admin.get(f"/admin/exams/{env['practice']}/deliver")
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '按班收发' in html or '发练习' in html

        resp = _post(admin, f"/admin/exams/{env['practice']}/release",
                     {'class_id': env['cls_a']})
        assert resp.status_code == 302
        acc = ExamClassAccess.query.filter_by(
            exam_id=env['practice'], class_id=env['cls_a']).first()
        assert acc is not None and acc.released_at is not None
        assert ExamClassAccess.query.filter_by(
            exam_id=env['practice'], class_id=env['cls_b']).first() is None

    stu_a = _client(app, student_id=env['stu_a'], student_name='发放学生A',
                    student_class_id=env['cls_a'])
    stu_b = _client(app, student_id=env['stu_b'], student_name='发放学生B',
                    student_class_id=env['cls_b'])
    ids_a = [e['id'] for e in stu_a.get('/api/exams').get_json()['data']]
    ids_b = [e['id'] for e in stu_b.get('/api/exams').get_json()['data']]
    assert env['practice'] in ids_a, '已发放练习应出现在本班学生列表'
    assert env['practice'] not in ids_b, '未发放班级学生不应看到练习'
    # 本班学生可进入练习作答（开考/作答通道开放），外班 403
    assert stu_a.get(f"/api/exams/{env['practice']}").status_code == 200
    assert stu_b.get(f"/api/exams/{env['practice']}").status_code == 403

    # 收回本班练习
    with app.app_context():
        admin = _client(app, is_admin=True, admin_name='管理员')
        assert _post(admin, f"/admin/exams/{env['practice']}/collect",
                     {'class_id': env['cls_a']}).status_code == 302
        acc = ExamClassAccess.query.filter_by(
            exam_id=env['practice'], class_id=env['cls_a']).first()
        assert acc.collected_at is not None


def test_admin_deliver_exam_mode(app, env):
    with app.app_context():
        admin = _client(app, is_admin=True, admin_name='管理员')
        assert admin.get(f"/admin/exams/{env['exam']}/deliver").status_code == 200
        assert _post(admin, f"/admin/exams/{env['exam']}/release",
                     {'class_id': env['cls_a']}).status_code == 302
        acc = ExamClassAccess.query.filter_by(
            exam_id=env['exam'], class_id=env['cls_a']).first()
        assert acc is not None and acc.released_at is not None
        assert _post(admin, f"/admin/exams/{env['exam']}/collect",
                     {'class_id': env['cls_a']}).status_code == 302
        assert ExamClassAccess.query.filter_by(
            exam_id=env['exam'], class_id=env['cls_a']).first().collected_at


def test_teacher_general_deliver_and_permissions(app, env):
    teacher = _client(app, is_teacher=True, teacher_id=env['teacher'],
                      teacher_name='收发测试教师', teacher_mode='edit')
    with app.app_context():
        page = teacher.get(
            f"/teacher/exams/{env['t_exam']}/deliver?back=/teacher/builtin-bank")
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '发卷' in html and '/teacher/builtin-bank' in html

        # 只能发任教班级：本班成功，非任教班 403
        assert _post(teacher, f"/teacher/exams/{env['t_exam']}/release",
                     {'class_id': env['cls_a']}).status_code == 302
        acc = ExamClassAccess.query.filter_by(
            exam_id=env['t_exam'], class_id=env['cls_a']).first()
        assert acc is not None and acc.released_at is not None
        assert _post(teacher, f"/teacher/exams/{env['t_exam']}/release",
                     {'class_id': env['cls_b']}).status_code == 403
        # 他人试卷 403
        assert teacher.get(
            f"/teacher/exams/{env['other_exam']}/deliver").status_code == 403
        assert _post(teacher, f"/teacher/exams/{env['other_exam']}/release",
                     {'class_id': env['cls_a']}).status_code == 403
        # 只读模式不可发放
        readonly = _client(app, is_teacher=True, teacher_id=env['teacher'],
                           teacher_name='收发测试教师', teacher_mode='readonly')
        assert readonly.get(
            f"/teacher/exams/{env['t_exam']}/deliver").status_code == 302
        # 非教师/匿名拒绝
        anon = _client(app)
        assert anon.get(
            f"/teacher/exams/{env['t_exam']}/deliver").status_code == 302


def test_deliver_entry_contracts():
    admin_tpl = open('templates/admin_exams.html', encoding='utf-8').read()
    assert 'admin_exam_deliver' in admin_tpl
    spa = open('frontend/views/AdminExams.js', encoding='utf-8').read()
    assert "/deliver'" in spa
    gaokao = open('templates/teacher_builtin_bank.html', encoding='utf-8').read()
    assert 'exam_management.teacher_exam_deliver' in gaokao
    tpl = open('templates/exam_deliver.html', encoding='utf-8').read()
    assert 'release_url' in tpl and 'collect_url' in tpl
