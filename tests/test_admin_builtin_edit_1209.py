# -*- coding: utf-8 -*-
"""内置题库管理员编辑与管理总览回归（2026-12-09）。"""
import json
import uuid
from pathlib import Path

import pytest

from app import create_app
from app.extensions import db
from app.models import (GaokaoOption, GaokaoPaper, GaokaoQuestion, Question,
                        SubQuestion, SystemConfig)

CSRF = 't'
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def app():
    application = create_app()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


def _admin_client(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(is_admin=True, admin_name='内置题库管理员',
                    csrf_token=CSRF)
    return client


def _post(client, path, data=None):
    data = dict(data or {})
    data['csrf_token'] = CSRF
    return client.post(path, data=data, headers={'X-CSRFToken': CSRF})


@pytest.fixture()
def gaokao_case(app):
    suffix = uuid.uuid4().hex[:8]
    with app.app_context():
        paper = GaokaoPaper(code=f'PG-EDIT-{suffix}', exam_type='普通高考',
                            year=2024, region='测试', paper_name='编辑测试卷')
        db.session.add(paper)
        db.session.flush()
        question = GaokaoQuestion(
            paper_id=paper.id, seq=1, qtype='single_choice',
            stem_html='<p>原标题</p>', stem_text='原标题', option_count=2,
            score=5.0, source_label='编辑测试卷第1题', answer_text='B',
            solution_text='原解析')
        db.session.add(question)
        db.session.flush()
        db.session.add_all([
            GaokaoOption(question_id=question.id, label='A', content='甲',
                         is_correct=False),
            GaokaoOption(question_id=question.id, label='B', content='乙',
                         is_correct=True),
        ])
        copy = Question(question_type='single', content='<p>原标题</p>',
                        options='A.甲|B.乙', answer='B', score=5.0,
                        analysis='原解析', is_builtin=True,
                        gaokao_source_id=question.id)
        db.session.add(copy)
        db.session.commit()
        ids = dict(paper=paper.id, question=question.id, copy=copy.id)
    try:
        yield ids
    finally:
        with app.app_context():
            Question.query.filter_by(id=ids['copy']).delete(
                synchronize_session=False)
            GaokaoOption.query.filter_by(question_id=ids['question']).delete(
                synchronize_session=False)
            GaokaoQuestion.query.filter_by(id=ids['question']).delete(
                synchronize_session=False)
            GaokaoPaper.query.filter_by(id=ids['paper']).delete(
                synchronize_session=False)
            db.session.commit()


def test_admin_math_bank_edit_syncs_copy(app, gaokao_case):
    admin = _admin_client(app)
    path = f"/admin/builtin-bank/questions/{gaokao_case['question']}/edit"
    page = admin.get(path)
    assert page.status_code == 200
    assert '编辑内置高考题' in page.get_data(as_text=True)
    resp = _post(admin, path, {
        'qtype': 'single_choice', 'score': '6',
        'stem_html': '<p>新题干 $x=1$</p>', 'stem_text': '新题干',
        'answer_text': 'B', 'solution_text': '新解析',
        'option_label': ['A', 'B', 'C'],
        'option_content': ['甲改', '乙改', '丙新增'],
        'option_correct': ['A', 'C'],
    })
    assert resp.status_code == 302
    with app.app_context():
        src = db.session.get(GaokaoQuestion, gaokao_case['question'])
        assert src.score == 6.0
        assert src.stem_html == '<p>新题干 $x=1$</p>'
        assert src.answer_text == 'AC'
        options = GaokaoOption.query.filter_by(
            question_id=src.id).order_by(GaokaoOption.label).all()
        assert [(o.label, o.content, o.is_correct) for o in options] == [
            ('A', '甲改', True), ('B', '乙改', False), ('C', '丙新增', True)]
        copy = db.session.get(Question, gaokao_case['copy'])
        assert '新题干' in copy.content
        assert '丙新增' in copy.options
        assert copy.answer == 'AC'
        assert copy.analysis == '新解析'


def test_admin_it_bank_filter_and_sub_ui(app):
    suffix = uuid.uuid4().hex[:8]
    with app.app_context():
        builtin = Question(
            question_type='comprehensive', content=f'__admin_it_{suffix}',
            answer='', score=20.0, is_builtin=True,
            background=f'信息科技·2025级综合分析·测试{suffix}')
        regular = Question(question_type='single',
                           content=f'__admin_regular_{suffix}',
                           options='A.甲|B.乙', answer='A', score=2.0)
        db.session.add_all([builtin, regular])
        db.session.flush()
        builtin.sub_questions = [
            SubQuestion(question_type='single', order=1, content='子题一',
                        options='A.甲|B.乙', answer='A', score=2.0),
            SubQuestion(question_type='multiple', order=2, content='子题二',
                        options='A.甲|B.乙|C.丙|D.丁', answer='ACD',
                        score=18.0),
        ]
        db.session.commit()
        builtin_id, regular_id = builtin.id, regular.id
    try:
        admin = _admin_client(app)
        html = admin.get('/admin/questions?source=it_bank').get_data(
            as_text=True)
        assert f'__admin_it_{suffix}' in html
        assert f'__admin_regular_{suffix}' not in html
        assert '编辑内置题' not in html  # 该页没有此按钮，但筛选提示存在
        assert '当前仅显示信息科技内置题库' in html
        sub_html = admin.get(
            f'/admin/questions/manage_sub/{builtin_id}').get_data(as_text=True)
        assert 'sub-actions' in sub_html
        assert '上移' in sub_html and '下移' in sub_html
        assert 'bi-trash"></i> 删除' in sub_html
        assert 'editSubModal' in sub_html and 'openEditSub' in sub_html
    finally:
        with app.app_context():
            SubQuestion.query.filter_by(question_id=builtin_id).delete(
                synchronize_session=False)
            Question.query.filter(
                Question.id.in_([builtin_id, regular_id])).delete(
                    synchronize_session=False)
            db.session.commit()


def test_edit_existing_sub_question_updates_fields_and_total(app):
    with app.app_context():
        parent = Question(question_type='comprehensive',
                          content='__edit_sub_parent', score=20.0)
        db.session.add(parent)
        db.session.flush()
        first = SubQuestion(question_type='single', order=1,
                            content='原小题一', options='A.甲|B.乙',
                            answer='A', score=2.0)
        second = SubQuestion(question_type='multiple', order=2,
                             content='原小题二', options='A.甲|B.乙|C.丙|D.丁',
                             answer='ABCD', score=18.0)
        parent.sub_questions = [first, second]
        db.session.commit()
        parent_id, sub_id = parent.id, second.id
    try:
        admin = _admin_client(app)
        resp = _post(admin, f'/admin/questions/edit_sub/{sub_id}', {
            'sub_type': 'multiple', 'sub_content': '修改后的小题',
            'sub_options': 'A.甲|B.乙|C.丙|D.丁', 'sub_answer': 'acd',
            'sub_score': '10', 'sub_image_url': '',
        })
        assert resp.status_code == 302
        with app.app_context():
            sub = db.session.get(SubQuestion, sub_id)
            assert sub.content == '修改后的小题'
            assert sub.answer == 'ACD'
            assert sub.score == 10.0
            assert db.session.get(Question, parent_id).score == 12.0
    finally:
        with app.app_context():
            SubQuestion.query.filter_by(question_id=parent_id).delete(
                synchronize_session=False)
            Question.query.filter_by(id=parent_id).delete(
                synchronize_session=False)
            db.session.commit()


def test_admin_dashboard_has_subject_step_before_teacher(app):
    admin = _admin_client(app)
    html = admin.get('/admin/dashboard').get_data(as_text=True)
    assert '添加学科' in html
    assert '学科设置' in html
    assert html.index('添加学科') < html.index('建教师账号')
    # 按钮不允许被 flex 压缩
    assert '.check-row > .btn, .step > .btn' in html
    assert 'white-space:nowrap' in html


def test_it_bank_corrections_fix_known_values(app):
    with app.app_context():
        SystemConfig.query.filter(
            SystemConfig.key == 'it_bank_correction_version').delete(
                synchronize_session=False)
        stale_ids = [qid for (qid,) in db.session.query(Question.id).filter(
            Question.background.in_([
                '信息科技·2025级综合分析·第68题',
                '信息科技·2025级综合分析·样题']))]
        if stale_ids:
            SubQuestion.query.filter(
                SubQuestion.question_id.in_(stale_ids)).delete(
                    synchronize_session=False)
            Question.query.filter(Question.id.in_(stale_ids)).delete(
                synchronize_session=False)
        q68 = Question(question_type='comprehensive', content='第68题',
                       score=20.0, is_builtin=True,
                       background='信息科技·2025级综合分析·第68题')
        sample = Question(question_type='comprehensive', content='样题',
                          score=20.0, is_builtin=True,
                          background='信息科技·2025级综合分析·样题')
        db.session.add_all([q68, sample])
        db.session.flush()
        q68.sub_questions = [SubQuestion(
            question_type='multiple', order=6, content='最后一题',
            options='A.甲|B.乙|C.丙|D.丁', answer='ABCD', score=4.0)]
        sample.sub_questions = [
            SubQuestion(question_type='single', order=i, content=f'小题{i}',
                        options='A.甲|B.乙', answer='A', score=score)
            for i, score in enumerate([3.0, 3.0, 3.0, 3.0, 4.0, 4.0], 1)]
        db.session.commit()
        q68_id, sample_id = q68.id, sample.id
        from app.services import it_bank_import
        assert it_bank_import._CORRECTION_VERSION
        assert it_bank_import.apply_bank_corrections() == 2
        last = db.session.get(Question, q68_id).sub_questions[0]
        assert last.answer == 'ACD'
        assert [s.score for s in sorted(
            db.session.get(Question, sample_id).sub_questions,
            key=lambda s: s.order)] == [2.0, 2.0, 2.0, 9.0, 3.0, 2.0]
        assert it_bank_import.apply_bank_corrections() == 0
        SystemConfig.query.filter(
            SystemConfig.key == 'it_bank_correction_version').delete(
                synchronize_session=False)
        SubQuestion.query.filter(SubQuestion.question_id.in_(
            [q68_id, sample_id])).delete(synchronize_session=False)
        Question.query.filter(Question.id.in_([q68_id, sample_id])).delete(
            synchronize_session=False)
        db.session.commit()


def test_bank_json_contains_corrected_answers():
    bank_path = ROOT / 'builtin-it-tiku' / 'bank.json'
    if not bank_path.is_file():
        pytest.skip('纯源码环境没有离线题库产物')
    bank = json.loads(bank_path.read_text(encoding='utf-8'))
    q68 = next(q for q in bank['questions']
               if q['background'] == '信息科技·2025级综合分析·第68题')
    assert sorted(q68['subs'], key=lambda s: s['no'])[-1]['answer'] == 'ACD'
    sample = next(q for q in bank['questions']
                  if q['background'] == '信息科技·2025级综合分析·样题')
    assert [s['score'] for s in sorted(
        sample['subs'], key=lambda s: s['no'])] == [2, 2, 2, 9, 3, 2]
