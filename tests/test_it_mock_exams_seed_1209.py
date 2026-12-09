# -*- coding: utf-8 -*-
"""21 套模拟卷随包种子：幂等、缺题回滚、产物一致性。"""
import json
import uuid
from pathlib import Path

import pytest

from app import create_app
from app.extensions import db
from app.models import (Exam, ExamClassAccess, ExamQuestion, Question,
                        SystemConfig)
from app.services import it_mock_exams

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope='module')
def app():
    application = create_app()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


def _payload(backgrounds, name):
    return {'meta': {'version': 1, 'subject': '信息科技', 'count': 1},
            'exams': [{'name': name, 'duration': 60, 'is_active': True,
                       'is_visible': True, 'is_enabled': False,
                       'is_collected': False, 'allow_view_results': True,
                       'paper_show_answers': True,
                       'paper_show_analysis': True,
                       'questions': backgrounds}]}


@pytest.fixture()
def seed_env(app, tmp_path, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    source = tmp_path / 'mock_exams.json'
    state_key = f'__seed_state_{suffix}'
    version_key = f'__seed_version_{suffix}'
    monkeypatch.setattr(it_mock_exams, '_SOURCE_JSON', source)
    monkeypatch.setattr(it_mock_exams, '_STATE_KEY', state_key)
    monkeypatch.setattr(it_mock_exams, '_VERSION_KEY', version_key)
    monkeypatch.setattr(it_mock_exams, '_bank_ready', lambda: True)
    monkeypatch.delenv('ITSTUDY_SKIP_IT_BANK_IMPORT', raising=False)
    exam_name = f'__seed_exam_{suffix}'
    question = None
    with app.app_context():
        question = Question(question_type='single', content='种子题',
                            options='A.甲|B.乙', answer='B', score=2.0,
                            is_builtin=True,
                            background=f'信息科技·种子{suffix}·#1')
        db.session.add(question)
        db.session.commit()
        qid = question.id
    try:
        yield source, qid, state_key, version_key, exam_name
    finally:
        with app.app_context():
            db.session.rollback()
            names = [exam_name]
            exam_ids = [eid for (eid,) in db.session.query(Exam.id).filter(
                Exam.name.in_(names)).all()]
            if exam_ids:
                ExamClassAccess.query.filter(
                    ExamClassAccess.exam_id.in_(exam_ids)).delete(
                    synchronize_session=False)
                ExamQuestion.query.filter(
                    ExamQuestion.exam_id.in_(exam_ids)).delete(
                    synchronize_session=False)
                Exam.query.filter(Exam.id.in_(exam_ids)).delete(
                    synchronize_session=False)
            Question.query.filter_by(id=qid).delete()
            SystemConfig.query.filter(
                SystemConfig.key.in_([state_key, version_key])).delete(
                synchronize_session=False)
            db.session.commit()


def test_seed_creates_and_is_idempotent(app, seed_env):
    source, qid, _state_key, version_key, exam_name = seed_env
    with app.app_context():
        q = db.session.get(Question, qid)
        background = q.background
        source.write_text(json.dumps(
            _payload([background], exam_name), ensure_ascii=False), encoding='utf8')
        assert it_mock_exams.run_seed() == 1
        exam = Exam.query.filter_by(name=exam_name).one()
        assert exam.teacher_id is None
        assert exam.is_enabled is False and exam.is_collected is False
        assert ExamQuestion.query.filter_by(exam_id=exam.id).count() == 1
        assert it_mock_exams.run_seed() == 0
        # 版本已写入；删除后不复活
        ExamQuestion.query.filter_by(exam_id=exam.id).delete()
        db.session.delete(exam)
        db.session.commit()
        assert it_mock_exams.run_seed() == 0
        assert SystemConfig.get(version_key) == '1'


def test_seed_missing_question_rolls_back(app, seed_env):
    source, _qid, state_key, _version_key, exam_name = seed_env
    with app.app_context():
        SystemConfig.query.filter(
            SystemConfig.key == state_key).delete(
            synchronize_session=False)
        db.session.commit()
    source.write_text(json.dumps(
        _payload(['不存在的题'], exam_name), ensure_ascii=False), encoding='utf8')
    with app.app_context():
        with pytest.raises(ValueError):
            it_mock_exams.run_seed()
        assert db.session.query(Exam).filter_by(name=exam_name).count() == 0
        assert it_mock_exams.seed_state().startswith('failed:')


def test_packaged_mock_exams_fixture_matches_bank():
    bank_path = ROOT / 'builtin-it-tiku' / 'bank.json'
    mock_path = ROOT / 'builtin-it-tiku' / 'mock_exams.json'
    if not bank_path.is_file() or not mock_path.is_file():
        pytest.skip('纯源码环境没有离线题库/模拟卷产物')
    bank = json.loads(bank_path.read_text('utf8'))['questions']
    by_background = {q['background']: q for q in bank}
    payload = json.loads(mock_path.read_text('utf8'))
    exams = payload['exams']
    assert len(exams) == 21
    for exam in exams:
        assert len(exam['questions']) == 29
        kinds = [by_background[bg]['kind'] for bg in exam['questions']]
        assert kinds.count('single') == 25
        assert kinds.count('python_fill') == 3
        assert kinds.count('comprehensive') == 1
