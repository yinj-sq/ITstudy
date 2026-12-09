# -*- coding: utf-8 -*-
"""21 套信息科技模拟卷随包种子。

安装包携带 ``builtin-it-tiku/mock_exams.json``（只有试卷定义和题目
background，不含数据库）。题库导入完成后按定义幂等创建 21 套试卷：
管理员所有（teacher_id=None）、所属学科信息科技、默认未发卷。
已存在的同名卷绝不修改或复活。
"""
import json
import os
import threading
from pathlib import Path

from flask import current_app
from sqlalchemy import text

from app.extensions import db
from app.models import Exam, Question, Subject, link_questions_to_exam_bulk, resequence_exam

_SOURCE_JSON = Path(__file__).resolve().parents[2] / 'builtin-it-tiku' / 'mock_exams.json'
_STATE_KEY = 'it_mock_exams_seed_state'
_VERSION_KEY = 'it_mock_exams_seed_version'
_SEED_VERSION = '1'
_LOCK = threading.Lock()
_THREAD = None


def _config(key):
    from app.models import SystemConfig
    return SystemConfig.get(key)


def seed_state():
    return _config(_STATE_KEY) or 'pending'


def _complete():
    return _config(_VERSION_KEY) == _SEED_VERSION


def _bank_ready():
    from app.services import it_bank_import
    return it_bank_import._complete()


def _set_state(value):
    from app.models import SystemConfig
    SystemConfig.set(_STATE_KEY, value)
    db.session.commit()


def _start(app):
    global _THREAD
    with _LOCK:
        if _THREAD and _THREAD.is_alive():
            return False
        if os.environ.get('ITSTUDY_SKIP_IT_BANK_IMPORT') == '1':
            return False
        if _complete():
            return False
        if not Path(_SOURCE_JSON).is_file():
            if seed_state() != 'failed:缺少数据源':
                _set_state('failed:缺少数据源')
            return False

        def worker():
            with app.app_context():
                try:
                    run_seed()
                except Exception:
                    app.logger.exception('信息科技模拟卷种子创建失败')

        _THREAD = threading.Thread(target=worker, name='it-mock-exams-seed', daemon=True)
        _THREAD.start()
        return True


def schedule_seed(app):
    return _start(app)


def _load_payload():
    payload = json.loads(Path(_SOURCE_JSON).read_text(encoding='utf-8'))
    meta = payload.get('meta') or {}
    exams = payload.get('exams') or []
    if meta.get('version') != 1 or meta.get('count') != len(exams) or not exams:
        raise ValueError('模拟卷种子版本或数量校验失败')
    return meta, exams


def run_seed():
    """幂等创建缺失的模拟卷；返回新增套数。"""
    if os.environ.get('ITSTUDY_SKIP_IT_BANK_IMPORT') == '1':
        return 0
    if _complete():
        return 0
    if not _bank_ready():
        _set_state('pending:题库尚未导入')
        return 0
    locked = db.session.execute(
        text('SELECT pg_try_advisory_xact_lock(621, 1220)')).scalar()
    if not locked:
        db.session.rollback()
        return 0
    try:
        meta, exam_specs = _load_payload()
        subject = Subject.query.filter_by(name=meta.get('subject') or '信息科技').first()
        if subject is None:
            raise ValueError('缺少学科：信息科技')
        names = [spec['name'] for spec in exam_specs]
        if len(set(names)) != len(names):
            raise ValueError('模拟卷名称重复')
        backgrounds = [background for spec in exam_specs
                       for background in spec.get('questions') or []]
        rows = {q.background: q.id for q in Question.query.filter(
            Question.background.in_(set(backgrounds)),
            Question.is_builtin.is_(True)).all()}
        missing = [background for background in backgrounds if background not in rows]
        if missing:
            raise ValueError(f'题库缺少题目：{missing[:3]}')
        existing = {name for (name,) in db.session.query(Exam.name).filter(
            Exam.name.in_(names)).all()}
        added = 0
        for spec in exam_specs:
            if spec['name'] in existing:
                continue
            exam = Exam(
                name=spec['name'], subject_id=subject.id,
                duration=spec.get('duration') or 60, teacher_id=None,
                is_active=bool(spec.get('is_active', True)),
                is_visible=bool(spec.get('is_visible', True)),
                is_enabled=bool(spec.get('is_enabled', False)),
                is_collected=bool(spec.get('is_collected', False)),
                allow_view_results=bool(spec.get('allow_view_results', True)),
                paper_show_answers=bool(spec.get('paper_show_answers', True)),
                paper_show_analysis=bool(spec.get('paper_show_analysis', True)),
            )
            db.session.add(exam)
            db.session.flush()
            ids = [rows[background] for background in spec['questions']]
            if link_questions_to_exam_bulk(ids, exam.id) != len(ids):
                raise ValueError(f'{spec["name"]} 题目挂载不完整')
            resequence_exam(exam.id)
            added += 1
        from app.models import SystemConfig
        SystemConfig.set(_VERSION_KEY, _SEED_VERSION)
        SystemConfig.set(_STATE_KEY, f'done:新增 {added} 套')
        db.session.commit()
        current_app.logger.info('信息科技模拟卷种子完成：新增 %d 套', added)
        return added
    except Exception as exc:
        db.session.rollback()
        from app.models import SystemConfig
        SystemConfig.set(_STATE_KEY, 'failed:' + str(exc)[:150])
        db.session.commit()
        raise
