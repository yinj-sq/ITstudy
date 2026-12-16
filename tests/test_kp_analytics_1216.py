# -*- coding: utf-8 -*-
"""知识点掌握度（v1）与错题/AI 联动回归（2026-12-16）。

- 基于 GaokaoQuestionKp 标注统计学生已公布成绩中各知识点得分率
  （只取主考点、支持部分得分、排除待人工批改题与未公布成绩试卷）；
- /student/knowledge 页面展示得分率与薄弱知识点；
- 错题本/错题重练显示知识点标签；AI 学情注入薄弱知识点。
"""
import json
import uuid
from datetime import datetime

import pytest

from app import create_app
from app.extensions import db
from app.models import (AIChatMessage, Class, Exam, ExamQuestion,
                        GaokaoKp, GaokaoPaper, GaokaoQuestion,
                        GaokaoQuestionKp, Question, Result, ReviewItem, Student)

CSRF = 'kp-csrf'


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
        cls = Class(name=f'__kp_cls_{sfx}')
        db.session.add(cls)
        db.session.flush()
        stu = Student(name='知识点学生', student_number=f'__kp_s_{sfx}',
                      student_class=cls.name, class_id=cls.id, grade='高一',
                      has_changed_password=True, is_activated=True)
        stu.set_password('pass123456')
        db.session.add(stu)

        paper = GaokaoPaper(code=f'__kp_paper_{sfx}', exam_type='普通高考',
                            year=2025, paper_name=f'知识点卷{sfx}')
        db.session.add(paper)
        db.session.flush()
        gq_ids = []
        for seq in range(1, 6):
            gq = GaokaoQuestion(paper_id=paper.id, seq=seq,
                                qtype='single_choice', stem_text=f'题{seq}',
                                stem_html=f'<p>题{seq}</p>', score=10,
                                difficulty=0.5)
            db.session.add(gq)
            db.session.flush()
            gq_ids.append(gq.id)

        kp_parent = GaokaoKp(code=f'__kp_math_{sfx}', name='数学知识',
                             level=1, path='数学知识')
        db.session.add(kp_parent)
        db.session.flush()
        kp_func = GaokaoKp(code=f'__kp_func_{sfx}', name='函数',
                           parent_id=kp_parent.id, level=2,
                           path='数学知识/函数')
        kp_set = GaokaoKp(code=f'__kp_set_{sfx}', name='集合',
                          parent_id=kp_parent.id, level=2,
                          path='数学知识/集合')
        kp_seq = GaokaoKp(code=f'__kp_seq_{sfx}', name='数列',
                          parent_id=kp_parent.id, level=2,
                          path='数学知识/数列')
        kp_der = GaokaoKp(code=f'__kp_der_{sfx}', name='导数',
                          parent_id=kp_parent.id, level=2,
                          path='数学知识/导数')
        db.session.add_all([kp_func, kp_set, kp_seq, kp_der])
        db.session.flush()
        # q1 主考点=函数、次考点=集合（只取主考点）；q2=集合；q3=导师（待批改）；q4=数列（部分得分）
        db.session.add_all([
            GaokaoQuestionKp(question_id=gq_ids[0], kp_id=kp_func.id,
                             weight=1.0, is_primary=True),
            GaokaoQuestionKp(question_id=gq_ids[0], kp_id=kp_set.id,
                             weight=0.5, is_primary=False),
            GaokaoQuestionKp(question_id=gq_ids[1], kp_id=kp_set.id,
                             weight=1.0, is_primary=True),
            GaokaoQuestionKp(question_id=gq_ids[2], kp_id=kp_der.id,
                             weight=1.0, is_primary=True),
            GaokaoQuestionKp(question_id=gq_ids[3], kp_id=kp_seq.id,
                             weight=1.0, is_primary=True),
        ])

        exam = Exam(name=f'__kp_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True, is_collected=True,
                    duration=60, allow_view_results=True)
        hidden = Exam(name=f'__kp_hidden_{sfx}', exam_mode='exam',
                      is_active=True, is_visible=True, is_enabled=True,
                      duration=60, allow_view_results=False)
        db.session.add_all([exam, hidden])
        db.session.flush()

        qc_func = Question(exam_id=exam.id, question_type='single',
                           content='函数题错题内容', options='A.甲|B.乙',
                           answer='A', score=10, analysis='函数解析',
                           is_builtin=True, gaokao_source_id=gq_ids[0])
        qc_set = Question(exam_id=exam.id, question_type='single',
                          content='集合题正确内容', options='A.甲|B.乙',
                          answer='A', score=10, is_builtin=True,
                          gaokao_source_id=gq_ids[1])
        qc_manual = Question(exam_id=exam.id, question_type='short_answer',
                             content='导数解答题待批改', answer='', score=10,
                             is_builtin=True, gaokao_source_id=gq_ids[2])
        qc_seq = Question(exam_id=exam.id, question_type='fill',
                          content='数列填空题', answer='1|2', score=10,
                          is_builtin=True, gaokao_source_id=gq_ids[3])
        qc_hidden = Question(exam_id=hidden.id, question_type='single',
                             content='隐藏卷导数题', options='A.甲|B.乙',
                             answer='A', score=10, is_builtin=True,
                             gaokao_source_id=gq_ids[4])
        db.session.add_all([qc_func, qc_set, qc_manual, qc_seq, qc_hidden])
        db.session.flush()

        scores = {str(qc_func.id): 0, str(qc_set.id): 10,
                  str(qc_manual.id): 0, str(qc_seq.id): 4}
        manual = {str(qc_manual.id): {
            'max_score': 10, 'manual_score': None, 'auto_graded': False,
            'student_answer': '作答', 'question_type': 'short_answer'}}
        db.session.add(Result(
            student_id=stu.id, exam_id=exam.id, exam_mode='exam',
            answers='{}', scores=json.dumps(scores), total_score=14,
            grading_status='auto_graded', manual_scores=json.dumps(manual),
            submit_time=datetime.now()))
        db.session.add(Result(
            student_id=stu.id, exam_id=hidden.id, exam_mode='exam',
            answers='{}', scores=json.dumps({str(qc_hidden.id): 0}),
            total_score=0, grading_status='auto_graded',
            submit_time=datetime.now()))
        db.session.commit()
        return {
            'cls': cls.id, 'stu': stu.id, 'exam': exam.id,
            'hidden': hidden.id, 'paper': paper.id,
            'gq_ids': gq_ids,
            'q_func': qc_func.id, 'q_set': qc_set.id,
            'q_manual': qc_manual.id, 'q_seq': qc_seq.id,
            'q_hidden': qc_hidden.id,
            'kp_codes': [f'__kp_math_{sfx}', f'__kp_func_{sfx}',
                         f'__kp_set_{sfx}', f'__kp_seq_{sfx}',
                         f'__kp_der_{sfx}'],
        }


def _cleanup(app, ids):
    with app.app_context():
        AIChatMessage.query.filter_by(student_id=ids['stu']).delete(
            synchronize_session=False)
        qids = [ids['q_func'], ids['q_set'], ids['q_manual'],
                ids['q_seq'], ids['q_hidden']]
        ReviewItem.query.filter_by(student_id=ids['stu']).delete(
            synchronize_session=False)
        Result.query.filter(Result.student_id == ids['stu']).delete(
            synchronize_session=False)
        ExamQuestion.query.filter(ExamQuestion.exam_id.in_(
            [ids['exam'], ids['hidden']])).delete(synchronize_session=False)
        Question.query.filter(Question.id.in_(qids)).delete(
            synchronize_session=False)
        Exam.query.filter(Exam.id.in_(
            [ids['exam'], ids['hidden']])).delete(synchronize_session=False)
        GaokaoQuestionKp.query.filter(GaokaoQuestionKp.question_id.in_(
            ids['gq_ids'])).delete(synchronize_session=False)
        # 先删子知识点再删父知识点（自引用外键）
        GaokaoKp.query.filter(GaokaoKp.code.in_(ids['kp_codes']),
                              GaokaoKp.parent_id.isnot(None)).delete(
            synchronize_session=False)
        GaokaoKp.query.filter(GaokaoKp.code.in_(ids['kp_codes'])).delete(
            synchronize_session=False)
        GaokaoQuestion.query.filter(GaokaoQuestion.id.in_(
            ids['gq_ids'])).delete(synchronize_session=False)
        GaokaoPaper.query.filter_by(id=ids['paper']).delete(
            synchronize_session=False)
        Student.query.filter_by(id=ids['stu']).delete(synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        db.session.commit()


def _client(app, stu_id):
    client = app.test_client()
    with client.session_transaction() as s:
        s['student_id'] = stu_id
        s['student_name'] = '知识点学生'
        s['student_class_id'] = None
        s['csrf_token'] = CSRF
    return client


def test_collect_kp_stats_primary_only_and_filters(app):
    from app.services import kp_analytics
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            stats = kp_analytics.collect_kp_stats(ids['stu'])
            by_name = {s['name']: s for s in stats}
            assert set(by_name) == {'函数', '集合', '数列'}, set(by_name)
        assert '导数' not in by_name, '待人工批改开放题与未公布卷题不应计入'
        func = by_name['函数']
        assert func['attempted'] == 1 and func['wrong_count'] == 1
        assert func['score_rate'] == 0.0
        assert func['path'] == '数学知识/函数'
        # 只取主考点：函数题虽同时挂“集合”次考点，集合仍只统计自己的题
        st_set = by_name['集合']
        assert st_set['attempted'] == 1 and st_set['score_rate'] == 1.0
        assert st_set['wrong_count'] == 0
        seq = by_name['数列']
        assert seq['attempted'] == 1 and abs(seq['score_rate'] - 0.4) < 1e-9
        # 按得分率升序：函数(0) < 数列(0.4) < 集合(1.0)
        assert [s['name'] for s in stats] == ['函数', '数列', '集合']
        with app.app_context():
            weak = kp_analytics.weak_knowledge_points(ids['stu'])
            assert [w['name'] for w in weak] == ['函数', '数列']
    finally:
        _cleanup(app, ids)


def test_student_knowledge_page_and_wrong_tags(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        client = _client(app, ids['stu'])
        page = client.get('/student/knowledge')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '知识点掌握' in html
        assert '函数' in html and '集合' in html and '数列' in html
        assert '薄弱知识点' in html and '导数' not in html
        assert '错题本' in html

        wrong = client.get('/student/wrong-questions').get_data(as_text=True)
        assert '函数题错题内容' in wrong
        assert '函数' in wrong, '错题卡应显示知识点标签'

        redo = client.get(
            f"/student/wrong-questions/redo/q_{ids['q_func']}")
        assert redo.status_code == 200
        assert '函数' in redo.get_data(as_text=True)
    finally:
        _cleanup(app, ids)


def test_ai_profile_injects_weak_knowledge_points(app, monkeypatch):
    from app.blueprints import ai as ai_module
    seen = {}

    def fake_resolve():
        return True, {
            'api_key': 'server-key', 'api_url': 'https://ai.example/v1',
            'model': 'server-model', 'provider': 'openai',
            'max_tokens': 2048, 'temperature': 0.7,
            'needs_dns_pinning': False, 'config_mode': 'admin',
            'vision_enabled': False,
        }, 200

    def fake_call(provider, api_key, api_url, model, messages, max_tokens,
                  temperature, stream=False, needs_dns_pinning=False,
                  timeout=120, deepseek_options=None):
        seen['messages'] = messages
        return True, 'ok', 200, 'stop', None

    monkeypatch.setattr(ai_module, '_resolve_effective_config', fake_resolve)
    monkeypatch.setattr(ai_module, '_call_chat', fake_call)
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        client = _client(app, ids['stu'])
        resp = client.post('/api/ai/chat', json={
            'message': '帮我看看最近哪里薄弱', 'use_page_context': False,
        }, headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200, resp.get_data(as_text=True)[:300]
        system = seen['messages'][0]['content']
        assert '薄弱知识点' in system
        assert '函数（得分率 0%' in system
        assert '数列（得分率 40%' in system
    finally:
        _cleanup(app, ids)


def test_exam_kp_stats_and_teacher_page(app):
    from app.services import kp_analytics
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        # 追加第二名学生的成绩：函数得分满分、集合 0 分 → 函数均分率 50%
        with app.app_context():
            stu2 = Student(name='知识点学生2',
                           student_number=f'__kp_s2_{sfx}',
                           student_class='', has_changed_password=True,
                           is_activated=True)
            stu2.set_password('pass123456')
            db.session.add(stu2)
            db.session.flush()
            scores2 = {str(ids['q_func']): 10, str(ids['q_set']): 0}
            db.session.add(Result(
                student_id=stu2.id, exam_id=ids['exam'], exam_mode='exam',
                answers='{}', scores=json.dumps(scores2), total_score=10,
                grading_status='auto_graded', submit_time=datetime.now()))
            db.session.commit()
            stu2_id = stu2.id
        try:
            with app.app_context():
                stats = kp_analytics.collect_exam_kp_stats(ids['exam'])
                by_name = {s['name']: s for s in stats}
            assert '函数' in by_name and '集合' in by_name and '数列' in by_name
            func = by_name['函数']
            assert func['attempted'] == 2 and func['student_count'] == 2
            assert abs(func['score_rate'] - 0.5) < 1e-9 and func['wrong_count'] == 1
            assert by_name['集合']['student_count'] == 2
            assert abs(by_name['集合']['score_rate'] - 0.5) < 1e-9
            assert by_name['集合']['wrong_count'] == 1

            admin = _client(app, ids['stu'])
            with admin.session_transaction() as s:
                s.pop('student_id', None)
                s['is_admin'] = True
                s['admin_name'] = '管理员'
            page = admin.get(f"/admin/exam/{ids['exam']}/knowledge")
            assert page.status_code == 200
            html = page.get_data(as_text=True)
            assert '知识点分析' in html and '函数' in html and '集合' in html
            assert '平均得分率' in html

            # 学生身份无权查看教师端知识点分析
            student = _client(app, ids['stu'])
            assert student.get(
                f"/teacher/exam/{ids['exam']}/knowledge").status_code == 403
        finally:
            with app.app_context():
                Result.query.filter_by(student_id=stu2_id).delete(
                    synchronize_session=False)
                Student.query.filter_by(id=stu2_id).delete(
                    synchronize_session=False)
                db.session.commit()
    finally:
        _cleanup(app, ids)


def test_collect_kp_stats_ewma_recency_weighted(app):
    from datetime import timedelta
    from app.services import kp_analytics
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            scores = {
                str(ids['q_func']): 10,
                str(ids['q_set']): 10,
                str(ids['q_manual']): 0,
                str(ids['q_seq']): 10,
            }
            manual = {str(ids['q_manual']): {
                'max_score': 10, 'manual_score': None, 'auto_graded': False,
                'student_answer': '作答', 'question_type': 'short_answer'}}
            db.session.add(Result(
                student_id=ids['stu'], exam_id=ids['exam'],
                exam_mode='practice', answers='{}',
                scores=json.dumps(scores), total_score=30,
                grading_status='pending_review',
                manual_scores=json.dumps(manual),
                submit_time=datetime.now() + timedelta(days=1)))
            db.session.commit()
            stats = kp_analytics.collect_kp_stats(ids['stu'])
            by_name = {s['name']: s for s in stats}
            func = by_name['函数']
            assert func['attempted'] == 2
            assert abs(func['score_rate'] - 0.5) < 1e-9
            # 先 0 后 1：EWMA = 0.35 * 1 + 0.65 * 0 = 0.35
            assert abs(func['ewma_rate'] - 0.35) < 1e-9
            seq = by_name['数列']
            assert abs(seq['score_rate'] - 0.7) < 1e-9
            # 先 0.4 后 1.0：EWMA = 0.35*1 + 0.65*0.4 = 0.61
            assert abs(seq['ewma_rate'] - 0.61) < 1e-9
            page = _client(app, ids['stu']).get('/student/knowledge')
            assert page.status_code == 200
            assert 'EWMA' in page.get_data(as_text=True)
    finally:
        _cleanup(app, ids)


def test_collect_kp_stats_bkt_mastery_and_heatmap(app):
    from app.services import kp_analytics
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        with app.app_context():
            stats = kp_analytics.collect_kp_stats(ids['stu'])
            by_name = {s['name']: s for s in stats}
            # 一次答错：BKT 初始 0.15 → 观测后验 → 加入学习迁移，仍为低掌握概率
            func = by_name['函数']
            assert 0.0 < func['bkt_mastery'] < 1.0
            expected_wrong = (
                (0.15 * 0.1) / (0.15 * 0.1 + 0.85 * 0.75) * (1 - 0.2) + 0.2)
            assert abs(func['bkt_mastery'] - expected_wrong) < 1e-6
            # 一次答对的知识点掌握概率显著高于答错
            assert by_name['集合']['bkt_mastery'] > func['bkt_mastery']
            assert by_name['集合']['bkt_mastery'] > 0.5
        page = _client(app, ids['stu']).get('/student/knowledge')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '知识点热力图' in html and 'BKT 掌握概率' in html
    finally:
        _cleanup(app, ids)
