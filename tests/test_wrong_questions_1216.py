# -*- coding: utf-8 -*-
"""错题本聚合与错题重练回归（2026-12-16）。

- /student/wrong-questions 聚合本人已公布成绩中的错题（含综合题小题），
  排除答对题、未公布成绩试卷的题、以及人工批改未完成的开放题；
- /student/wrong-questions/redo/<key> 仅允许本人可见成绩所属题目，
  即时判分复用 auto_score 并展示正确答案与解析（不写入成绩）；
- 越权/隐藏卷题/不存在题 404。
"""
import json
import uuid
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.extensions import db
from app.models import (Class, Exam, ExamAttempt, ExamQuestion, Question,
                        Result, ReviewItem, Student, SubQuestion)

CSRF = 'wrong-q-csrf'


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
        cls = Class(name=f'__wq_cls_{sfx}')
        stu1 = Student(name='错题学生1', student_number=f'__wq_s1_{sfx}',
                       student_class=cls.name, class_id=cls.id,
                       has_changed_password=True, is_activated=True)
        stu2 = Student(name='错题学生2', student_number=f'__wq_s2_{sfx}',
                       student_class=cls.name, class_id=cls.id,
                       has_changed_password=True, is_activated=True)
        for s in (stu1, stu2):
            s.set_password('pass123456')
        db.session.add_all([cls, stu1, stu2])
        db.session.flush()

        exam = Exam(name=f'__wq_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    is_collected=True, duration=60, allow_view_results=True)
        hidden_exam = Exam(name=f'__wq_hidden_{sfx}', exam_mode='exam',
                           is_active=True, is_visible=True, is_enabled=True,
                           is_collected=True, duration=60,
                           allow_view_results=False)
        exam3 = Exam(name=f'__wq_exam3_{sfx}', exam_mode='exam',
                     is_active=True, is_visible=True, is_enabled=True,
                     is_collected=True, duration=60, allow_view_results=True)
        # 已公布但未收卷的考试：错题本与重练均不得提前暴露（防在考泄题）
        uncollected_exam = Exam(name=f'__wq_open_{sfx}', exam_mode='exam',
                                is_active=True, is_visible=True,
                                is_enabled=True, is_collected=False,
                                duration=60, allow_view_results=True)
        db.session.add_all([exam, hidden_exam, exam3, uncollected_exam])
        db.session.flush()

        q_single_wrong = Question(exam_id=exam.id, question_type='single',
                                  content='单选题错题内容', options='A.甲|B.乙',
                                  answer='A', score=10, analysis='解析文本：选甲。')
        q_single_ok = Question(exam_id=exam.id, question_type='single',
                               content='单选题正确内容', options='A.甲|B.乙',
                               answer='B', score=10)
        q_fill_wrong = Question(exam_id=exam.id, question_type='fill',
                                content='填空题错题内容', answer='北京|上海',
                                score=10)
        q_short = Question(exam_id=exam.id, question_type='short_answer',
                           content='开放题内容待批改', answer='', score=10)
        q_comp = Question(exam_id=exam.id, question_type='comprehensive',
                          content='综合题背景', answer='', score=0)
        db.session.add_all([q_single_wrong, q_single_ok, q_fill_wrong,
                            q_short, q_comp])
        db.session.flush()
        sub_wrong = SubQuestion(question_id=q_comp.id, question_type='single',
                                content='综合题错题小题内容', options='A.甲|B.乙|C.丙|D.丁',
                                answer='C', score=5, order=1)
        sub_ok = SubQuestion(question_id=q_comp.id, question_type='single',
                             content='综合题正确小题内容', options='A.甲|B.乙|C.丙|D.丁',
                             answer='D', score=5, order=2)
        q_hidden = Question(exam_id=hidden_exam.id, question_type='single',
                            content='隐藏卷错题内容', options='A.甲|B.乙',
                            answer='A', score=10)
        q_other = Question(exam_id=exam3.id, question_type='single',
                           content='他人试卷错题内容', options='A.甲|B.乙',
                           answer='A', score=10)
        q_open = Question(exam_id=uncollected_exam.id, question_type='single',
                          content='未收卷考试错题内容', options='A.甲|B.乙',
                          answer='A', score=10)
        db.session.add_all([sub_wrong, sub_ok, q_hidden, q_other, q_open])
        db.session.flush()

        scores = {
            str(q_single_wrong.id): 0,
            str(q_single_ok.id): 10,
            str(q_fill_wrong.id): 0,
            str(q_short.id): 0,
            f'sub_{sub_wrong.id}': 0,
            f'sub_{sub_ok.id}': 5,
        }
        manual = {str(q_short.id): {
            'max_score': 10, 'manual_score': None, 'auto_graded': False,
            'student_answer': '我的作答', 'question_type': 'short_answer'}}
        db.session.add(Result(
            student_id=stu1.id, exam_id=exam.id, exam_mode='exam',
            answers='{}', scores=json.dumps(scores), total_score=15,
            grading_status='auto_graded',
            manual_scores=json.dumps(manual), submit_time=datetime.now()))
        db.session.add(Result(
            student_id=stu1.id, exam_id=hidden_exam.id, exam_mode='exam',
            answers='{}', scores=json.dumps({str(q_hidden.id): 0}),
            total_score=0, grading_status='auto_graded',
            submit_time=datetime.now()))
        # exam3：只有 stu1 有成绩，stu2 不应能重做 exam3 的题
        db.session.add(Result(
            student_id=stu1.id, exam_id=exam3.id, exam_mode='exam',
            answers='{}', scores=json.dumps({str(q_other.id): 0}),
            total_score=0, grading_status='auto_graded',
            submit_time=datetime.now()))
        db.session.add(Result(
            student_id=stu1.id, exam_id=uncollected_exam.id, exam_mode='exam',
            answers='{}', scores=json.dumps({str(q_open.id): 0}),
            total_score=0, grading_status='auto_graded',
            submit_time=datetime.now()))
        db.session.commit()
        return {
            'cls': cls.id, 'stu1': stu1.id, 'stu2': stu2.id,
            'exams': [exam.id, hidden_exam.id, exam3.id, uncollected_exam.id],
            'q_single_wrong': q_single_wrong.id,
            'q_single_ok': q_single_ok.id,
            'q_fill_wrong': q_fill_wrong.id,
            'sub_wrong': sub_wrong.id,
            'q_hidden': q_hidden.id,
            'q_other': q_other.id,
            'q_open': q_open.id,
        }


def _cleanup(app, ids):
    with app.app_context():
        ReviewItem.query.filter(ReviewItem.student_id.in_(
            [ids['stu1'], ids['stu2']])).delete(synchronize_session=False)
        Result.query.filter(Result.student_id.in_(
            [ids['stu1'], ids['stu2']])).delete(synchronize_session=False)
        ExamAttempt.query.filter(ExamAttempt.exam_id.in_(
            ids['exams'])).delete(synchronize_session=False)
        ExamQuestion.query.filter(ExamQuestion.exam_id.in_(
            ids['exams'])).delete(synchronize_session=False)
        qids = [r[0] for r in db.session.query(Question.id).filter(
            Question.exam_id.in_(ids['exams'])).all()]
        if qids:
            SubQuestion.query.filter(SubQuestion.question_id.in_(qids)).delete(
                synchronize_session=False)
        Question.query.filter(Question.exam_id.in_(ids['exams'])).delete(
            synchronize_session=False)
        Exam.query.filter(Exam.id.in_(ids['exams'])).delete(
            synchronize_session=False)
        Student.query.filter(Student.id.in_(
            [ids['stu1'], ids['stu2']])).delete(synchronize_session=False)
        Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
        db.session.commit()


def _client(app, stu_id):
    client = app.test_client()
    with client.session_transaction() as s:
        s['student_id'] = stu_id
        s['student_name'] = '错题学生'
        s['student_class_id'] = None
        s['csrf_token'] = CSRF
    return client


def _post(client, path, data):
    body = dict(data)
    body['csrf_token'] = CSRF
    return client.post(path, data=body, headers={'X-CSRFToken': CSRF})


def test_wrong_questions_list_aggregates_and_filters(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        client = _client(app, ids['stu1'])
        resp = client.get('/student/wrong-questions')
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert '单选题错题内容' in html
        assert '填空题错题内容' in html
        assert '综合题错题小题内容' in html
        assert '单选题正确内容' not in html
        assert '综合题正确小题内容' not in html
        assert '隐藏卷错题内容' not in html, '未公布成绩试卷的错题不应展示'
        assert '未收卷考试错题内容' not in html, '未收卷考试不应提前展示错题'
        assert '开放题内容待批改' not in html, '人工批改未完成的开放题不计入错题'
        assert '重做此题' in html and '错题本' in html
        # 学生端导航有错题本入口
        assert '/student/wrong-questions' in html
    finally:
        _cleanup(app, ids)


def test_redo_question_grades_and_shows_analysis(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        client = _client(app, ids['stu1'])
        url = f"/student/wrong-questions/redo/q_{ids['q_single_wrong']}"
        page = client.get(url)
        assert page.status_code == 200
        assert '单选题错题内容' in page.get_data(as_text=True)

        ok = _post(client, url, {'answer': 'A'})
        assert ok.status_code == 200
        body = ok.get_data(as_text=True)
        assert '回答正确' in body
        assert '解析文本：选甲。' in body
        assert '正确答案' in body and 'A' in body

        bad = _post(client, url, {'answer': 'B'})
        bad_body = bad.get_data(as_text=True)
        assert '回答错误' in bad_body
        assert '正确答案' in bad_body
        assert '解析文本：选甲。' in bad_body

        # 填空题多空 |
        fill_url = f"/student/wrong-questions/redo/q_{ids['q_fill_wrong']}"
        fill_ok = _post(client, fill_url, {'answer': '北京|上海'})
        assert '回答正确' in fill_ok.get_data(as_text=True)
        fill_bad = _post(client, fill_url, {'answer': '北京|广州'})
        assert '回答错误' in fill_bad.get_data(as_text=True)

        # 综合题小题
        sub_url = f"/student/wrong-questions/redo/sub_{ids['sub_wrong']}"
        sub_ok = _post(client, sub_url, {'answer': 'C'})
        assert '回答正确' in sub_ok.get_data(as_text=True)
        sub_bad = _post(client, sub_url, {'answer': 'D'})
        assert '回答错误' in sub_bad.get_data(as_text=True)
        # 重练不写入成绩
        with app.app_context():
            assert Result.query.filter_by(
                student_id=ids['stu1']).count() == 4
    finally:
        _cleanup(app, ids)


def test_redo_respects_ownership_and_visibility(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        stu1 = _client(app, ids['stu1'])
        stu2 = _client(app, ids['stu2'])
        # 未公布成绩试卷的题：即便本人有成绩也拒绝
        assert stu1.get(
            f"/student/wrong-questions/redo/q_{ids['q_hidden']}").status_code == 404
        # 其他学生没有该卷成绩：不能重做
        assert stu2.get(
            f"/student/wrong-questions/redo/q_{ids['q_other']}").status_code == 404
        assert stu2.get(
            f"/student/wrong-questions/redo/q_{ids['q_single_wrong']}").status_code == 404
        # 未收卷考试（即使 allow_view_results=True）不能提前重练看答案
        assert stu1.get(
            f"/student/wrong-questions/redo/q_{ids['q_open']}").status_code == 404
        # 答对的题不属于错题本，不能通过重练接口取答案解析
        assert stu1.get(
            f"/student/wrong-questions/redo/q_{ids['q_single_ok']}").status_code == 404
        # 不存在的题 / 非法 key
        assert stu1.get('/student/wrong-questions/redo/q_99999999').status_code == 404
        assert stu1.get('/student/wrong-questions/redo/bad-key').status_code == 404
    finally:
        _cleanup(app, ids)


def test_due_review_items_by_interval(app):
    from app.services.wrong_questions import due_review_items
    sfx = uuid.uuid4().hex[:8]
    ids = _setup(app, sfx)
    try:
        client = _client(app, ids['stu1'])
        # 刚做错（今天）的题：未到 1 天间隔，不进入今日复习
        html = client.get('/student/wrong-questions').get_data(as_text=True)
        assert '今日待复习' not in html
        # 把成绩时间改到 2 天前 → 错 1 次的题按 1 天间隔到期
        with app.app_context():
            r = Result.query.filter_by(
                student_id=ids['stu1'], exam_id=ids['exams'][0]).one()
            r.submit_time = datetime.now() - timedelta(days=2)
            db.session.commit()
        html = client.get('/student/wrong-questions').get_data(as_text=True)
        assert '今日待复习' in html
        assert '单选题错题内容' in html
        # 服务函数：间隔随错误次数增加（2 次 → 3 天）
        item = {'wrong_count': 2,
                'last_wrong_time': datetime.now() - timedelta(days=2)}
        assert due_review_items([item]) == []
        item['last_wrong_time'] = datetime.now() - timedelta(days=3)
        assert len(due_review_items([item])) == 1
    finally:
        _cleanup(app, ids)
