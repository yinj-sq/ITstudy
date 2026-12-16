# -*- coding: utf-8 -*-
"""教学与产品收尾功能回归（2026-12-16）。

覆盖：按节次考勤标注与统计、教师个人题库导入/入卷/删除、通用知识点标签与
EWMA/BKT 参数调整、信息科技知识点分类、按知识点覆盖度/难度自动组卷。
"""
from datetime import date, datetime
import io
import json
import uuid

import pytest
from openpyxl import Workbook, load_workbook

from app import create_app
from app.extensions import db
from app.models import (AttendancePeriodMark, Class, Exam, ExamQuestion,
                        GaokaoKp, GaokaoPaper, GaokaoQuestion,
                        GaokaoQuestionKp, Log, Question, Result, Student,
                        SystemConfig, Teacher)

CSRF = 'teachprod-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


def _client(app, **sess):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return c


def _post(client, path, data=None, **headers):
    body = dict(data or {})
    body.setdefault('csrf_token', CSRF)
    hdrs = {'X-CSRFToken': CSRF}
    hdrs.update(headers)
    return client.post(path, data=body, headers=hdrs)


def _xlsx_bytes(rows):
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_attendance_period_mark_and_summary(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__tp_cls_{sfx}')
        stu = Student(name='节次学生', student_number=f'__tp_s_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, stu])
        db.session.flush()
        stu.class_id = cls.id
        db.session.commit()
        ids = {'cls': cls.id, 'stu': stu.id}
    admin = _client(app, is_admin=True, admin_name='管理员')
    today = date.today().isoformat()
    try:
        resp = _post(admin, '/admin/attendance/period-mark', {
            'date': today, 'class_id': str(ids['cls']),
            'student_id': str(ids['stu']), 'period': '第1节',
            'status': 'late', 'note': '迟到3分钟',
        }, **{'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200 and resp.json['success']
        data = admin.get('/admin/attendance/period-data', query_string={
            'date': today, 'class_id': ids['cls'],
            'period': '第1节'}).json['data']
        assert data['stats']['total'] == 1
        assert data['stats']['late'] == 1 and data['stats']['offline'] == 0
        row = data['rows'][0]
        assert row['status'] == 'late' and row['note'] == '迟到3分钟'
        summaries = {s['period_name']: s for s in data['summaries']}
        assert '第1节' in summaries and summaries['第1节']['late'] == 1
        # 再次标注同一节次覆盖状态
        resp = _post(admin, '/admin/attendance/period-mark', {
            'date': today, 'class_id': str(ids['cls']),
            'student_id': str(ids['stu']), 'period': '第1节',
            'status': 'leave', 'note': '改请假',
        }, **{'X-Requested-With': 'XMLHttpRequest'})
        assert resp.json['success']
        with app.app_context():
            assert AttendancePeriodMark.query.filter_by(
                class_id=ids['cls'], student_id=ids['stu']).count() == 1
            mark = AttendancePeriodMark.query.filter_by(
                class_id=ids['cls'], student_id=ids['stu']).one()
            assert mark.status == 'leave' and mark.note == '改请假'
    finally:
        with app.app_context():
            AttendancePeriodMark.query.filter_by(class_id=ids['cls']).delete(
                synchronize_session=False)
            Student.query.filter_by(id=ids['stu']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
            db.session.commit()


def test_teacher_personal_question_bank_import_compose_delete(app):
    sfx = uuid.uuid4().hex[:8]
    content = f'__tp_personal_{sfx}'
    with app.app_context():
        teacher = Teacher(username=f'__tp_t_{sfx}', display_name='题库教师')
        teacher.set_password('pass123456')
        other = Teacher(username=f'__tp_o_{sfx}', display_name='他师')
        other.set_password('pass123456')
        db.session.add_all([teacher, other])
        db.session.flush()
        exam = Exam(name=f'__tp_exam_{sfx}', teacher_id=teacher.id,
                    exam_mode='exam', is_active=True, is_visible=True,
                    is_enabled=False, duration=60)
        other_exam = Exam(name=f'__tp_oexam_{sfx}', teacher_id=other.id,
                          exam_mode='exam', is_active=True, is_visible=True,
                          is_enabled=False, duration=60)
        db.session.add_all([exam, other_exam])
        db.session.commit()
        ids = {'teacher': teacher.id, 'other': other.id,
               'exam': exam.id, 'oexam': other_exam.id}
    client = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                     teacher_name='题库教师', teacher_mode='edit')
    try:
        rows = [
            ['题型', '题干', '选项(竖线|分隔)', '答案', '解析', '分值',
             '知识点(可选)', '难度(可选)'],
            ['单选题', content, '甲|乙', 'A', '解析', 2,
             'Python 程序设计、算法与数据结构', 0.8],
        ]
        resp = _post(client, '/teacher/questions/import_wizard', {
            'exam_id': str(ids['exam']),
        }, files=None)
        assert resp.status_code in (200, 302)
        # 上面不带文件应提示选择文件
        resp = client.post('/teacher/questions/import_wizard', data={
            'csrf_token': CSRF, 'exam_id': str(ids['exam']),
            'file': (io.BytesIO(_xlsx_bytes(rows)), 'q.xlsx'),
        }, content_type='multipart/form-data',
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200
        assert '导入完成：成功 1 题' in resp.get_data(as_text=True)
        with app.app_context():
            q = Question.query.filter_by(content=content).one()
            qid = q.id
            assert q.owner_teacher_id == ids['teacher']
            assert q.knowledge_point == 'Python 程序设计、算法与数据结构'
            assert abs(q.difficulty - 0.8) < 1e-9
            assert ExamQuestion.query.filter_by(
                exam_id=ids['exam'], question_id=qid).first() is not None
        page = client.get('/teacher/questions')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert content in html and 'Python 程序设计' in html
        # 其他教师不能挂载/删除该题
        other_client = _client(app, is_teacher=True, teacher_id=ids['other'],
                               teacher_name='他师', teacher_mode='edit')
        resp = _post(other_client, '/teacher/questions/add_to_exam', {
            'exam_id': str(ids['oexam']), 'question_ids': str(qid)})
        assert resp.status_code in (302, 403)
        with app.app_context():
            assert ExamQuestion.query.filter_by(
                exam_id=ids['oexam'], question_id=qid).first() is None
        # 教师将自己的题加入自己的另一张空卷
        with app.app_context():
            exam2 = Exam(name=f'__tp_exam2_{sfx}', teacher_id=ids['teacher'],
                         exam_mode='exam', is_active=True, is_visible=True,
                         is_enabled=False, duration=60)
            db.session.add(exam2)
            db.session.commit()
            exam2_id = exam2.id
        resp = _post(client, '/teacher/questions/add_to_exam', {
            'exam_id': str(exam2_id), 'question_ids': str(qid)})
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert ExamQuestion.query.filter_by(
                exam_id=exam2_id, question_id=qid).first() is not None
        # 从个人题库删除题目
        resp = _post(client, f'/teacher/questions/{qid}/delete')
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert db.session.get(Question, qid) is None
        # 模板下载包含知识点/难度列
        tpl = client.get('/teacher/questions/import_wizard/template')
        assert tpl.status_code == 200
        wb = load_workbook(io.BytesIO(tpl.data))
        header = [c.value for c in wb.active[1]]
        assert header[:6] == ['题型', '题干', '选项(竖线|分隔)', '答案', '解析', '分值']
        assert '知识点(可选)' in header and '难度(可选)' in header
    finally:
        with app.app_context():
            ExamQuestion.query.filter(ExamQuestion.exam_id.in_(
                [ids['exam'], ids['oexam']])).delete(synchronize_session=False)
            for e in Exam.query.filter(Exam.name.like(f'__tp_%exam%_{sfx}')).all():
                ExamQuestion.query.filter_by(exam_id=e.id).delete(
                    synchronize_session=False)
                db.session.delete(e)
            Question.query.filter_by(content=content).delete(
                synchronize_session=False)
            Log.query.filter(Log.action == '个人题库导入',
                             Log.detail.like(f'__tp_exam_{sfx}%')).delete(
                synchronize_session=False)
            Teacher.query.filter(Teacher.id.in_([
                ids['teacher'], ids['other']])).delete(synchronize_session=False)
            db.session.commit()


def test_generic_kp_analytics_and_tunable_params(app):
    from app.services import kp_analytics
    from app.services.kp_classifier import classify_knowledge_point
    assert classify_knowledge_point('以下哪个是 Python 列表操作？') == 'Python 程序设计'
    assert '网络与互联网' in classify_knowledge_point('HTTP 协议与 DNS 域名解析')
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__tp_kp_cls_{sfx}')
        teacher = Teacher(username=f'__tp_kpt_{sfx}', display_name='学情教师')
        teacher.set_password('pass123456')
        stu = Student(name='通用KP学生', student_number=f'__tp_kps_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, teacher, stu])
        db.session.flush()
        stu.class_id = cls.id
        exam = Exam(name=f'__tp_kp_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=60, allow_view_results=True,
                    teacher_id=teacher.id)
        db.session.add(exam)
        db.session.flush()
        q = Question(exam_id=exam.id, question_type='single',
                     content='Python 列表操作题', options='A.甲|B.乙',
                     answer='A', score=10,
                     knowledge_point='Python 程序设计', difficulty=0.7)
        db.session.add(q)
        db.session.flush()
        db.session.add(Result(
            student_id=stu.id, exam_id=exam.id, exam_mode='exam',
            answers='{}', scores=json.dumps({str(q.id): 0}),
            total_score=0, grading_status='auto_graded',
            submit_time=datetime.now()))
        db.session.commit()
        ids = {'cls': cls.id, 'teacher': teacher.id, 'stu': stu.id,
               'exam': exam.id, 'q': q.id}
    teacher_client = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                             teacher_name='学情教师', teacher_mode='edit')
    try:
        with app.app_context():
            stats = kp_analytics.collect_kp_stats(ids['stu'])
            generic = next(s for s in stats if s['name'] == 'Python 程序设计')
            assert generic['score_rate'] == 0.0
            assert generic['ewma_rate'] == 0.0
            assert 0.0 < generic['bkt_mastery'] < 1.0
            # 教师端单卷知识点分析也统计通用知识点
            exam_stats = kp_analytics.collect_exam_kp_stats(ids['exam'])
            assert any(s['name'] == 'Python 程序设计' for s in exam_stats)
            weak = kp_analytics.weak_knowledge_points(ids['stu'])
            assert any(w['name'] == 'Python 程序设计' for w in weak)
        # 教师调整 EWMA alpha / BKT 参数
        resp = _post(teacher_client, '/teacher/analytics/settings', {
            'ewma_alpha': '0.5', 'p_init': '0.2', 'p_learn': '0.25',
            'p_slip': '0.1', 'p_guess': '0.2', 'success_ratio': '0.6',
            'next': f'/teacher/exam/{ids["exam"]}/knowledge',
        })
        assert resp.status_code in (302, 303)
        with app.app_context():
            params = kp_analytics.get_mastery_params()
            assert abs(params['ewma_alpha'] - 0.5) < 1e-9
            assert abs(params['p_init'] - 0.2) < 1e-9
            assert abs(params['p_learn'] - 0.25) < 1e-9
        page = teacher_client.get(f'/teacher/exam/{ids["exam"]}/knowledge')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert 'Python 程序设计' in html and '掌握度模型参数' in html
    finally:
        with app.app_context():
            for key in ('kp_ewma_alpha', 'kp_bkt_p_init', 'kp_bkt_p_learn',
                        'kp_bkt_p_slip', 'kp_bkt_p_guess',
                        'kp_bkt_success_ratio'):
                db.session.query(SystemConfig).filter_by(key=key).delete(
                    synchronize_session=False)
            db.session.commit()
            SystemConfig._invalidate_cache()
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
            Teacher.query.filter_by(id=ids['teacher']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
            db.session.commit()


def test_auto_compose_gaokao_and_personal(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        paper = GaokaoPaper(code=f'__tp_paper_{sfx}', exam_type='普通高考',
                            year=2025, paper_name=f'自动组卷卷{sfx}')
        db.session.add(paper)
        db.session.flush()
        kp_parent = GaokaoKp(code=f'__tp_kp_p_{sfx}', name='函数',
                             level=1, path='函数')
        db.session.add(kp_parent)
        db.session.flush()
        kp_child = GaokaoKp(code=f'__tp_kp_c_{sfx}', name='导数',
                            parent_id=kp_parent.id, level=2, path='函数/导数')
        db.session.add(kp_child)
        db.session.flush()
        gqs = []
        for seq, diff, kp in ((1, 0.8, kp_parent), (2, 0.5, kp_child),
                              (3, 0.2, kp_child)):
            gq = GaokaoQuestion(paper_id=paper.id, seq=seq, qtype='single_choice',
                                stem_text=f'自动题{seq}', stem_html=f'<p>自动题{seq}</p>',
                                answer_text='A', score=5, difficulty=diff)
            db.session.add(gq)
            db.session.flush()
            db.session.add(GaokaoQuestionKp(question_id=gq.id, kp_id=kp.id,
                                            weight=1.0, is_primary=True))
            gqs.append(gq.id)
        teacher = Teacher(username=f'__tp_ac_t_{sfx}', display_name='组卷教师')
        teacher.set_password('pass123456')
        db.session.add(teacher)
        db.session.flush()
        p_q = Question(question_type='single', content='个人组卷题',
                       options='A.甲|B.乙', answer='A', score=5,
                       owner_teacher_id=teacher.id,
                       knowledge_point='Python 程序设计', difficulty=0.75)
        db.session.add(p_q)
        db.session.commit()
        ids = {'paper': paper.id, 'gqs': gqs, 'kp_p': kp_parent.id,
               'kp_c': kp_child.id, 'teacher': teacher.id, 'pq': p_q.id,
               'kp_codes': [kp_parent.code, kp_child.code]}
    admin = _client(app, is_admin=True, admin_name='管理员')
    try:
        # 管理员从高考题库按难度配额与知识点覆盖自动组卷
        resp = _post(admin, '/admin/exams/auto_compose', {
            'name': f'__tp_auto_gk_{sfx}', 'source': 'gaokao',
            'exam_mode': 'exam', 'duration': '60',
            'easy_count': '1', 'medium_count': '1', 'hard_count': '1',
            'kp_ids': [str(ids['kp_p']), str(ids['kp_c'])],
        })
        assert resp.status_code in (302, 303)
        with app.app_context():
            exam = Exam.query.filter_by(name=f'__tp_auto_gk_{sfx}').one()
            links = ExamQuestion.query.filter_by(exam_id=exam.id).all()
            assert len(links) == 3
            qids = [link.question_id for link in links]
            copies = Question.query.filter(Question.id.in_(qids)).all()
            assert len(copies) == 3
            assert all(c.gaokao_source_id in ids['gqs'] for c in copies)
            exam_id = exam.id
        # 教师从个人题库自动组卷
        teacher_client = _client(app, is_teacher=True,
                                 teacher_id=ids['teacher'],
                                 teacher_name='组卷教师', teacher_mode='edit')
        resp = _post(teacher_client, '/teacher/auto_compose', {
            'name': f'__tp_auto_p_{sfx}', 'source': 'personal',
            'exam_mode': 'exam', 'duration': '45',
            'easy_count': '1', 'medium_count': '0', 'hard_count': '0',
            'generic_kps': ['Python 程序设计'],
        })
        assert resp.status_code in (302, 303)
        with app.app_context():
            exam2 = Exam.query.filter_by(name=f'__tp_auto_p_{sfx}').one()
            assert exam2.teacher_id == ids['teacher']
            assert ExamQuestion.query.filter_by(
                exam_id=exam2.id, question_id=ids['pq']).first() is not None
            exam2_id = exam2.id
    finally:
        with app.app_context():
            for eid in [x for x in (
                    getattr(locals().get('exam'), 'id', None),
                    locals().get('exam_id'), locals().get('exam2_id')) if x]:
                links = ExamQuestion.query.filter_by(exam_id=eid).all()
                qids = [link.question_id for link in links]
                ExamQuestion.query.filter_by(exam_id=eid).delete(
                    synchronize_session=False)
                if qids:
                    Question.query.filter(Question.id.in_(qids)).delete(
                        synchronize_session=False)
            Exam.query.filter(Exam.name.in_([
                f'__tp_auto_gk_{sfx}', f'__tp_auto_p_{sfx}'])).delete(
                synchronize_session=False)
            # 清理高考副本可能复用的 gaokao_source_id 题目
            Question.query.filter(Question.gaokao_source_id.in_(
                ids['gqs'])).delete(synchronize_session=False)
            GaokaoQuestionKp.query.filter(GaokaoQuestionKp.question_id.in_(
                ids['gqs'])).delete(synchronize_session=False)
            Question.query.filter_by(id=ids['pq']).delete(
                synchronize_session=False)
            GaokaoQuestion.query.filter(GaokaoQuestion.id.in_(
                ids['gqs'])).delete(synchronize_session=False)
            GaokaoKp.query.filter(GaokaoKp.code.in_(ids['kp_codes']),
                                  GaokaoKp.parent_id.isnot(None)).delete(
                synchronize_session=False)
            GaokaoKp.query.filter(GaokaoKp.code.in_(ids['kp_codes'])).delete(
                synchronize_session=False)
            GaokaoPaper.query.filter_by(id=ids['paper']).delete(
                synchronize_session=False)
            Teacher.query.filter_by(id=ids['teacher']).delete(
                synchronize_session=False)
            db.session.commit()
