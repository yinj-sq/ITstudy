# -*- coding: utf-8 -*-
"""通用题库导入向导与试卷复制回归（2026-12-16）。"""
import io
import uuid

import pytest
from openpyxl import Workbook

from app import create_app
from app.extensions import db
from app.models import (Exam, ExamQuestion, Log, Question, Subject, Teacher,
                        teacher_subject)

CSRF = 'wizard-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


@pytest.fixture(scope='module', autouse=True)
def _dispose_engine_after_module(app):
    yield
    with app.app_context():
        db.engine.dispose()


def _client(app, **sess):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return c


def _post(client, path, data=None, files=None):
    body = dict(data or {})
    body.setdefault('csrf_token', CSRF)
    if files:
        body.update(files)
    return client.post(path, data=body, headers={'X-CSRFToken': CSRF})


def _xlsx_bytes(rows):
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _cleanup_questions(app, texts):
    with app.app_context():
        qids = [q.id for q in Question.query.filter(
            Question.content.in_(texts)).all()]
        if qids:
            Log.query.filter(Log.action == '通用题库导入',
                             Log.detail.like('%成功: %')).delete(
                synchronize_session=False)
        Question.query.filter(Question.content.in_(texts)).delete(
            synchronize_session=False)
        db.session.commit()


def test_import_wizard_template_download(app):
    admin = _client(app, is_admin=True, admin_name='管理员')
    page = admin.get('/admin/questions/import_wizard')
    assert page.status_code == 200
    assert '通用题库导入' in page.get_data(as_text=True)
    tpl = admin.get('/admin/questions/import_wizard/template')
    assert tpl.status_code == 200
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(tpl.data))
    ws = wb.active
    header = [c.value for c in ws[1]]
    assert header[:4] == ['题型', '题干', '选项(竖线|分隔)', '答案']
    assert ws.max_row >= 3  # 表头 + 示例


def test_import_wizard_imports_supported_types_and_reports_errors(app):
    sfx = uuid.uuid4().hex[:8]
    texts = [
        f'__wiz_single_{sfx}', f'__wiz_multi_{sfx}', f'__wiz_judge_{sfx}',
        f'__wiz_fill_{sfx}', f'__wiz_short_{sfx}', f'__wiz_bad_{sfx}',
    ]
    admin = _client(app, is_admin=True, admin_name='管理员')
    rows = [
        ['题型', '题干', '选项(竖线|分隔)', '答案', '解析', '分值'],
        ['单选题', texts[0], '列表|字典|元组|以上都是', 'd', '四个都是内置类型', 2],
        ['多选题', texts[1], 'HTML|CSS|JavaScript|PostgreSQL', 'c,a,b', 'PG 是数据库', ''],
        ['判断题', texts[2], '', '错误', 'HTTP 默认 80', 2],
        ['填空题', texts[3], '', '北京|上海', '', 2],
        ['简答题', texts[4], '', '', '开放作答', 5],
        ['综合题', texts[5], '', '', '', 10],     # 不支持 → 报错跳过
        ['单选题', f'__wiz_bad_score_{sfx}', 'A|x', 'A', '', -3],  # 分值非法
    ]
    try:
        resp = _post(admin, '/admin/questions/import_wizard', files={
            'file': (io.BytesIO(_xlsx_bytes(rows)), 'q.xlsx'),
        })
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert '导入完成：成功 5 题' in html
        assert '综合题' in html and '分值必须为正数' in html
        with app.app_context():
            by_text = {q.content: q for q in Question.query.filter(
                Question.content.in_(texts)).all()}
            assert len(by_text) == 5
            q_single = by_text[texts[0]]
            assert q_single.question_type == 'single'
            assert q_single.answer == 'D'
            assert q_single.options.startswith('A.列表|B.字典|C.元组|D.以上都是')
            assert q_single.analysis == '四个都是内置类型' and q_single.score == 2
            q_multi = by_text[texts[1]]
            assert q_multi.question_type == 'multiple' and q_multi.answer == 'ABC'
            assert q_multi.score == 5.0  # 留空默认 5 分
            q_judge = by_text[texts[2]]
            assert q_judge.question_type == 'judge' and q_judge.answer == 'false'
            q_fill = by_text[texts[3]]
            assert q_fill.question_type == 'fill' and q_fill.answer == '北京|上海'
            q_short = by_text[texts[4]]
            assert q_short.question_type == 'short_answer'
            assert q_short.answer == '' and q_short.analysis == '开放作答'
            assert not Question.query.filter_by(content=texts[5]).first()
    finally:
        _cleanup_questions(app, texts + [f'__wiz_bad_score_{sfx}'])


def test_import_wizard_attaches_to_exam_and_respects_lock(app):
    sfx = uuid.uuid4().hex[:8]
    content = f'__wiz_attach_{sfx}'
    with app.app_context():
        exam = Exam(name=f'__wiz_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=False,
                    duration=60)
        db.session.add(exam)
        db.session.commit()
        exam_id = exam.id
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        rows = [
            ['题型', '题干', '选项', '答案', '解析', '分值'],
            ['单选题', content, '甲|乙', 'A', '', 2],
        ]
        resp = _post(admin, '/admin/questions/import_wizard', data={
            'exam_id': str(exam_id),
        }, files={'file': (io.BytesIO(_xlsx_bytes(rows)), 'q.xlsx')})
        assert resp.status_code == 200
        with app.app_context():
            q = Question.query.filter_by(content=content).one()
            link = ExamQuestion.query.filter_by(
                exam_id=exam_id, question_id=q.id).first()
            assert link is not None, '选择试卷后应自动挂入该卷'
            # 已收卷试卷：组卷锁生效，拒绝导入
            ex = db.session.get(Exam, exam_id)
            ex.is_collected = True
            db.session.commit()
        resp2 = _post(admin, '/admin/questions/import_wizard', data={
            'exam_id': str(exam_id),
        }, files={'file': (io.BytesIO(_xlsx_bytes(rows)), 'q.xlsx')})
        assert resp2.status_code == 200
        assert '不可再添加' in resp2.get_data(as_text=True) or \
            '收卷' in resp2.get_data(as_text=True)
        with app.app_context():
            assert Question.query.filter_by(content=content).count() == 1
    finally:
        with app.app_context():
            ExamQuestion.query.filter_by(exam_id=exam_id).delete(
                synchronize_session=False)
            Question.query.filter_by(content=content).delete(
                synchronize_session=False)
            Log.query.filter(Log.action == '通用题库导入',
                             Log.detail.like(f'%__wiz_exam_{sfx}%')).delete(
                synchronize_session=False)
            Exam.query.filter_by(id=exam_id).delete(synchronize_session=False)
            db.session.commit()


def test_admin_and_teacher_copy_exam(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        subject = Subject(name=f'__cp_sub_{sfx}')
        teacher = Teacher(username=f'__cp_t_{sfx}', display_name='复制教师',
                          grade='高一')
        teacher.set_password('pass123456')
        teacher2 = Teacher(username=f'__cp_t2_{sfx}', display_name='其他教师',
                           grade='高一')
        teacher2.set_password('pass123456')
        db.session.add_all([subject, teacher, teacher2])
        db.session.flush()
        db.session.execute(teacher_subject.insert().values(
            teacher_id=teacher.id, subject_id=subject.id))
        exam = Exam(name=f'__cp_exam_{sfx}', exam_mode='practice',
                    subject_id=subject.id, duration=None,
                    allow_view_results=False, is_enabled=True,
                    paper_font='楷体', paper_show_answers=False)
        db.session.add(exam)
        db.session.flush()
        q1 = Question(exam_id=exam.id, question_type='single',
                      content=f'__cp_q1_{sfx}', options='A.甲|B.乙',
                      answer='A', score=2)
        q2 = Question(exam_id=exam.id, question_type='judge',
                      content=f'__cp_q2_{sfx}', answer='true', score=3)
        db.session.add_all([q1, q2])
        db.session.commit()
        ids = dict(subject=subject.id, teacher=teacher.id,
                   teacher2=teacher2.id, exam=exam.id, q1=q1.id, q2=q2.id)
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        assert _post(admin, f"/admin/exams/{ids['exam']}/copy").status_code == 302
        assert _post(admin, f"/admin/exams/{ids['exam']}/copy").status_code == 302
        with app.app_context():
            copies = Exam.query.filter(Exam.name.like(f'__cp_exam_{sfx} - 副本%')).order_by(Exam.id).all()
            assert len(copies) == 2
            names = [c.name for c in copies]
            assert names[0].endswith(' - 副本') and names[1].endswith(' - 副本2')
            c = copies[0]
            assert c.exam_mode == 'practice' and c.duration is None
            assert c.allow_view_results is False and c.paper_font == '楷体'
            assert c.paper_show_answers is False
            assert c.is_enabled is False and c.is_collected is False
            assert c.teacher_id is None
            qids = [row[0] for row in db.session.query(
                ExamQuestion.question_id).filter_by(exam_id=c.id).order_by(
                    ExamQuestion.position).all()]
            assert qids == [ids['q1'], ids['q2']], '应保持原题顺序'
            copy_ids = [c.id for c in copies]
        # 教师复制：非本人/非授权卷 403；教师创建副本 teacher_id 归属本人
        t2 = _client(app, is_teacher=True, teacher_id=ids['teacher2'],
                     teacher_name='其他教师', teacher_mode='edit')
        assert _post(t2, f"/teacher/exams/{ids['exam']}/copy").status_code == 403
        t = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                    teacher_name='复制教师', teacher_mode='edit')
        resp = _post(t, f"/teacher/exams/{ids['exam']}/copy")
        assert resp.status_code == 302
        with app.app_context():
            tc = Exam.query.filter(Exam.teacher_id == ids['teacher'],
                                   Exam.exam_mode == 'practice').order_by(
                Exam.id.desc()).first()
            assert tc is not None and '副本' in tc.name
            assert db.session.query(ExamQuestion).filter_by(
                exam_id=tc.id).count() == 2
            copy_ids.append(tc.id)
    finally:
        with app.app_context():
            extra = [r[0] for r in db.session.query(Exam.id).filter(
                Exam.name.like(f'__cp_exam_{sfx}%')).all()]
            if extra:
                ExamQuestion.query.filter(
                    ExamQuestion.exam_id.in_(extra)).delete(
                    synchronize_session=False)
                Question.query.filter(Question.exam_id.in_(extra)).delete(
                    synchronize_session=False)
                Exam.query.filter(Exam.id.in_(extra)).delete(
                    synchronize_session=False)
            db.session.execute(teacher_subject.delete().where(
                teacher_subject.c.teacher_id.in_([ids['teacher'], ids['teacher2']])))
            Teacher.query.filter(Teacher.id.in_(
                [ids['teacher'], ids['teacher2']])).delete(
                synchronize_session=False)
            Subject.query.filter_by(id=ids['subject']).delete(
                synchronize_session=False)
            db.session.commit()


def test_copy_ui_contracts():
    admin_tpl = open('templates/admin_exams.html', encoding='utf-8').read()
    assert 'admin_exam_copy' in admin_tpl
    spa = open('frontend/views/AdminExams.js', encoding='utf-8').read()
    assert 'copyExam' in spa and "/copy'" in spa
    gaokao = open('templates/teacher_builtin_bank.html', encoding='utf-8').read()
    assert 'teacher_exam_copy' in gaokao
