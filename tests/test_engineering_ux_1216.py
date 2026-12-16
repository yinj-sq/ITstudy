# -*- coding: utf-8 -*-
"""体验/工程化及可选增强回归（2026-12-16）。

覆盖：Alembic 迁移统一（v34 新表）、答题行为采集 API、解析复核队列（mock AI）、
题篮收藏与试卷导出 Wizard、/metrics、定时备份服务、大文件拆分兼容导出、
Jinja/SPA 双轨导航入口与模板批量无障碍补丁残留检查。
"""
import io
import os
import time
import uuid
import zipfile

import pytest
from openpyxl import load_workbook

from app import create_app
from app.extensions import db
from app.models import (AnswerBehavior, Class, Exam, ExamQuestion, Question,
                        QuestionAnalysisReview, QuestionBasketItem, Student,
                        Teacher)

CSRF = 'engux-csrf'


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


def _post(client, path, data=None, **headers):
    body = dict(data or {})
    body.setdefault('csrf_token', CSRF)
    hdrs = {'X-CSRFToken': CSRF}
    hdrs.update(headers)
    return client.post(path, data=body, headers=hdrs)


def _cleanup(ids):
    with app_ctx(ids):
        pass


class app_ctx:
    def __init__(self, ids):
        self.ids = ids

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        from app import create_app as _ca
        a = _ca()
        with a.app_context():
            i = self.ids
            AnswerBehavior.query.filter_by(exam_id=i.get('exam')).delete(
                synchronize_session=False)
            from app.models import ExamAttempt
            ExamAttempt.query.filter_by(exam_id=i.get('exam')).delete(
                synchronize_session=False)
            QuestionAnalysisReview.query.filter_by(
                question_id=i.get('q')).delete(synchronize_session=False)
            QuestionBasketItem.query.filter_by(question_id=i.get('q')).delete(
                synchronize_session=False)
            ExamQuestion.query.filter_by(exam_id=i.get('exam')).delete(
                synchronize_session=False)
            Question.query.filter_by(id=i.get('q')).delete(
                synchronize_session=False)
            Exam.query.filter_by(id=i.get('exam')).delete(
                synchronize_session=False)
            Student.query.filter_by(id=i.get('student')).delete(
                synchronize_session=False)
            Class.query.filter_by(id=i.get('cls')).delete(
                synchronize_session=False)
            Teacher.query.filter_by(id=i.get('teacher')).delete(
                synchronize_session=False)
            db.session.commit()


def test_schema_alembic_v34_tables(app):
    from sqlalchemy import inspect, text
    with app.app_context():
        assert app.config.get('SCHEMA_ENGINE') == 'alembic'
        version = db.session.execute(
            text('select version_num from alembic_version')).scalar()
        assert version == 'a5c7e9f1b3d6'
        tables = set(inspect(db.engine).get_table_names())
        assert {'answer_behavior', 'question_analysis_review',
                'question_basket_item'} <= tables


def test_schema_migrations_repairs_missing_table(app):
    """旧库曾被误 stamp 到 head 时，启动迁移仍应补建缺失表（v34 回归）。"""
    from sqlalchemy import inspect, text
    from app.services import schema_migrations as sm
    with app.app_context():
        db.session.execute(text('DROP TABLE IF EXISTS answer_behavior CASCADE'))
        db.session.commit()
        url = str(app.config.get('SQLALCHEMY_DATABASE_URI') or '')
        sm._DONE_URLS.discard(url)
        engine_used = sm.ensure_schema(app)
        assert engine_used == 'alembic'
        assert 'answer_behavior' in inspect(db.engine).get_table_names()


def test_answer_behavior_api_upsert_and_validation(app):
    sfx = uuid.uuid4().hex[:8]
    ids = {}
    with app.app_context():
        cls = Class(name=f'__ux_cls_{sfx}')
        stu = Student(name='行为学生', student_number=f'__ux_s_{sfx}',
                      student_class=cls.name, has_changed_password=True,
                      is_activated=True)
        stu.set_password('pass123456')
        exam = Exam(name=f'__ux_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=60)
        db.session.add_all([cls, stu, exam])
        db.session.flush()
        stu.class_id = cls.id
        q = Question(exam_id=exam.id, question_type='single',
                     content=f'行为采集题 {sfx}', options='A.甲|B.乙',
                     answer='A', score=5)
        db.session.add(q)
        db.session.commit()
        ids = {'cls': cls.id, 'student': stu.id, 'exam': exam.id, 'q': q.id}
    try:
        stu_client = _client(app, student_id=ids['student'], is_student=True)
        # 未开考（无开考记录）不得预写行为数据
        pre = stu_client.post(
            f'/api/exam/{ids["exam"]}/answer-behavior',
            json={'items': [{'question_id': ids['q'], 'elapsed_ms': 999}]},
            headers={'X-CSRFToken': CSRF})
        assert pre.status_code == 403
        with app.app_context():
            from datetime import datetime
            from app.models import ExamAttempt
            db.session.add(ExamAttempt(
                student_id=ids['student'], exam_id=ids['exam'],
                start_time=datetime.now()))
            db.session.commit()
        resp = stu_client.post(
            f'/api/exam/{ids["exam"]}/answer-behavior',
            json={'items': [
                {'question_id': ids['q'], 'elapsed_ms': 1200,
                 'modify_count': 2, 'confidence': 4},
                {'question_id': 99999999, 'elapsed_ms': 10,
                 'modify_count': 1, 'confidence': 5},
            ]},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200 and resp.json['success']
        assert resp.json['updated'] == 1
        # 再次上报：取 max(elapsed_ms)/max(modify_count)，confidence 更新
        resp = stu_client.post(
            f'/api/exam/{ids["exam"]}/answer-behavior',
            json={'question_id': ids['q'], 'elapsed_ms': 900,
                  'modify_count': 5, 'confidence': 2},
            headers={'X-CSRFToken': CSRF})
        assert resp.json['updated'] == 1
        with app.app_context():
            row = AnswerBehavior.query.filter_by(
                student_id=ids['student'], exam_id=ids['exam'],
                question_id=ids['q']).one()
            assert row.elapsed_ms == 1200
            assert row.modify_count == 5
            assert row.confidence == 2
        # 清空信心（传 null/空）应清除旧值；Infinity 不导致 500
        resp = stu_client.post(
            f'/api/exam/{ids["exam"]}/answer-behavior',
            json={'question_id': ids['q'], 'elapsed_ms': 'Infinity',
                  'confidence': ''},
            headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200
        with app.app_context():
            row = AnswerBehavior.query.filter_by(
                student_id=ids['student'], exam_id=ids['exam'],
                question_id=ids['q']).one()
            assert row.confidence is None and row.elapsed_ms == 1200
        bad = stu_client.post(f'/api/exam/{ids["exam"]}/answer-behavior',
                              json={'items': 'x'},
                              headers={'X-CSRFToken': CSRF})
        assert bad.status_code == 400
        anon = app.test_client().post(
            f'/api/exam/{ids["exam"]}/answer-behavior', json={'items': []})
        assert anon.status_code in (401, 403)
    finally:
        _cleanup(ids)


def test_analysis_review_queue_generate_approve_reject(app, monkeypatch):
    sfx = uuid.uuid4().hex[:8]
    ids = {}
    with app.app_context():
        teacher = Teacher(username=f'__ux_t_{sfx}', display_name='复核教师')
        teacher.set_password('pass123456')
        other = Teacher(username=f'__ux_o_{sfx}', display_name='其他教师')
        other.set_password('pass123456')
        db.session.add_all([teacher, other])
        db.session.flush()
        q = Question(question_type='single', content=f'复核题 {sfx}',
                     options='A.甲|B.乙', answer='A', score=5,
                     owner_teacher_id=teacher.id)
        q2 = Question(question_type='single', content=f'复核题2 {sfx}',
                      options='A.甲|B.乙', answer='B', score=5,
                      owner_teacher_id=teacher.id)
        db.session.add_all([q, q2])
        db.session.commit()
        ids = {'teacher': teacher.id, 'other': other.id,
               'q': q.id, 'q2': q2.id}
    from app.blueprints import ai as ai_bp_mod
    from app.services import analysis_review
    monkeypatch.setattr(ai_bp_mod, '_resolve_effective_config', lambda: (
        True, {'provider': 'openai', 'api_key': 'k',
               'api_url': 'https://api.example.com/v1', 'model': 'm',
               'max_tokens': 500, 'needs_dns_pinning': False}, 'ok'))
    monkeypatch.setattr(analysis_review, '_ai_call',
                        lambda *a, **k: (True, 'AI 生成的解析内容'))
    client = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                     teacher_name='复核教师', teacher_mode='edit')
    other_client = _client(app, is_teacher=True, teacher_id=ids['other'],
                           teacher_name='其他教师', teacher_mode='edit')
    try:
        page = client.get('/teacher/analysis_review')
        assert page.status_code == 200
        resp = _post(client, f'/teacher/analysis_review/generate/{ids["q"]}')
        assert resp.status_code in (302, 303)
        with app.app_context():
            draft = QuestionAnalysisReview.query.filter_by(
                question_id=ids['q']).one()
            assert draft.status == 'pending'
            assert draft.proposed_analysis == 'AI 生成的解析内容'
            draft_id = draft.id
        # 其他教师无权处理该题
        r = _post(other_client, f'/teacher/analysis_review/{draft_id}/approve')
        assert r.status_code == 403
        r = _post(client, f'/teacher/analysis_review/{draft_id}/approve',
                  {'review_note': '内容准确'})
        assert r.status_code in (302, 303)
        with app.app_context():
            draft = db.session.get(QuestionAnalysisReview, draft_id)
            q = db.session.get(Question, ids['q'])
            assert draft.status == 'approved' and draft.review_note == '内容准确'
            assert q.analysis == 'AI 生成的解析内容'
        # 第二题生成后驳回，不改题目解析
        _post(client, f'/teacher/analysis_review/generate/{ids["q2"]}')
        with app.app_context():
            draft2 = QuestionAnalysisReview.query.filter_by(
                question_id=ids['q2']).one()
            d2 = draft2.id
        _post(client, f'/teacher/analysis_review/{d2}/reject',
              {'review_note': '不采用'})
        with app.app_context():
            draft2 = db.session.get(QuestionAnalysisReview, d2)
            q2 = db.session.get(Question, ids['q2'])
            assert draft2.status == 'rejected'
            assert not q2.analysis
    finally:
        with app.app_context():
            QuestionAnalysisReview.query.filter(
                QuestionAnalysisReview.question_id.in_(
                    [ids['q'], ids['q2']])).delete(synchronize_session=False)
            Question.query.filter(Question.id.in_(
                [ids['q'], ids['q2']])).delete(synchronize_session=False)
            Teacher.query.filter(Teacher.id.in_(
                [ids['teacher'], ids['other']])).delete(synchronize_session=False)
            db.session.commit()


def test_basket_favorites_add_to_exam_and_export(app):
    sfx = uuid.uuid4().hex[:8]
    ids = {}
    with app.app_context():
        teacher = Teacher(username=f'__ux_bt_{sfx}', display_name='题篮教师')
        teacher.set_password('pass123456')
        db.session.add(teacher)
        db.session.flush()
        exam = Exam(name=f'__ux_bexam_{sfx}', teacher_id=teacher.id,
                    exam_mode='exam', is_active=True, is_visible=True,
                    is_enabled=False, duration=60)
        db.session.add(exam)
        db.session.flush()
        q = Question(question_type='single', content=f'题篮单选题 {sfx}',
                     options='A.甲|B.乙', answer='A', analysis='题篮解析',
                     score=5, owner_teacher_id=teacher.id,
                     knowledge_point='算法', difficulty=0.7)
        q_other = Question(question_type='single', content=f'他人题 {sfx}',
                           options='A.甲|B.乙', answer='A', score=5)
        db.session.add_all([q, q_other])
        db.session.commit()
        ids = {'teacher': teacher.id, 'exam': exam.id,
               'q': q.id, 'q_other': q_other.id}
    client = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                     teacher_name='题篮教师', teacher_mode='edit')
    try:
        _post(client, '/teacher/questions/basket/add',
              {'question_ids': [str(ids['q']), str(ids['q_other'])]})
        with app.app_context():
            rows = QuestionBasketItem.query.filter_by(
                owner_type='teacher', owner_id=ids['teacher']).all()
            assert [r.question_id for r in rows] == [ids['q']]
        page = client.get('/teacher/questions/basket')
        assert page.status_code == 200
        resp = _post(client, '/teacher/questions/basket/add_to_exam', {
            'exam_id': str(ids['exam']), 'question_ids': [str(ids['q'])]})
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert ExamQuestion.query.filter_by(
                exam_id=ids['exam'], question_id=ids['q']).count() == 1
        exp = client.get('/teacher/questions/basket/export')
        assert exp.status_code == 200
        wb = load_workbook(io.BytesIO(exp.data))
        ws = wb.worksheets[0]
        assert ws.cell(2, 1).value == '单选题'
        assert sfx in str(ws.cell(2, 2).value)
        exp2 = client.get(f'/teacher/exams/{ids["exam"]}/export_wizard')
        assert exp2.status_code == 200
        wb2 = load_workbook(io.BytesIO(exp2.data))
        assert sfx in str(wb2.worksheets[0].cell(2, 2).value)
        _post(client, '/teacher/questions/basket/remove',
              {'question_ids': [str(ids['q'])]})
        with app.app_context():
            assert QuestionBasketItem.query.filter_by(
                owner_type='teacher', owner_id=ids['teacher']).count() == 0
    finally:
        with app.app_context():
            QuestionBasketItem.query.filter_by(
                owner_type='teacher', owner_id=ids['teacher']).delete(
                synchronize_session=False)
            ExamQuestion.query.filter_by(exam_id=ids['exam']).delete(
                synchronize_session=False)
            Question.query.filter(Question.id.in_(
                [ids['q'], ids['q_other']])).delete(synchronize_session=False)
            Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
            Teacher.query.filter_by(id=ids['teacher']).delete(
                synchronize_session=False)
            db.session.commit()


def test_metrics_endpoint_optional_and_token(app):
    client = app.test_client()
    app.config['METRICS_ENABLED'] = False
    assert client.get('/metrics').status_code == 404
    app.config['METRICS_ENABLED'] = True
    app.config['METRICS_TOKEN'] = ''
    try:
        resp = client.get('/metrics')
        assert resp.status_code == 200
        text = resp.get_data(as_text=True)
        assert 'itstudy_app_info' in text
        assert 'itstudy_requests_total' in text
        app.config['METRICS_TOKEN'] = 's3cret-token'
        assert client.get('/metrics').status_code == 401
        assert client.get('/metrics', headers={
            'Authorization': 'Bearer wrong'}).status_code == 401
        ok = client.get('/metrics', headers={
            'Authorization': 'Bearer s3cret-token'})
        assert ok.status_code == 200
        assert 'itstudy_uptime_seconds' in ok.get_data(as_text=True)
    finally:
        app.config['METRICS_ENABLED'] = False
        app.config['METRICS_TOKEN'] = ''


def test_scheduled_backup_zip_encrypt_and_retention(tmp_path, monkeypatch):
    from app.services import scheduled_backup as sb
    from app.services.backup_crypto import decrypt_file

    base = tmp_path / 'base'
    uploads = base / 'static' / 'uploads' / 'demo'
    uploads.mkdir(parents=True)
    (uploads / 'a.txt').write_text('hello', encoding='utf-8')

    def fake_dump(dump_path, db_config, pg_dump_path=None, timeout=600):
        with open(dump_path, 'wb') as f:
            f.write(b'-- fake sql dump\n')
        return dump_path

    monkeypatch.setattr(sb, 'run_pg_dump', fake_dump)
    out_dir = tmp_path / 'backups'
    db_cfg = {'host': '127.0.0.1', 'port': 5432, 'name': 'itstudy_test',
              'user': 'u', 'password': 'p'}
    path = sb.create_backup(str(out_dir), include_uploads=True,
                            db_config=db_cfg, base_dir=str(base),
                            now=__import__('datetime').datetime(2026, 12, 16, 10, 0, 0))
    assert path.endswith('.zip') and os.path.isfile(path)
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        assert 'backup.sql' in names and 'backup_info.txt' in names
        assert 'uploads/demo/a.txt' in names
        assert 'fake sql' in zf.read('backup.sql').decode('utf-8')
    # 加密备份 + 解密往返
    enc = sb.create_backup(str(out_dir), encrypt_password='passw0rd!',
                           db_config=db_cfg, base_dir=str(base),
                           now=__import__('datetime').datetime(2026, 12, 16, 11, 0, 0))
    assert enc.endswith('.zip.enc')
    dec = str(tmp_path / 'decrypted.zip')
    decrypt_file(enc, dec, 'passw0rd!')
    with zipfile.ZipFile(dec) as zf:
        assert 'backup.sql' in zf.namelist()
    # 保留期清理
    old = out_dir / 'itstudy_backup_20200101_000000.zip'
    old.write_bytes(b'old')
    old_ts = time.time() - 40 * 86400
    os.utime(old, (old_ts, old_ts))
    newer = out_dir / 'other_file.zip'
    newer.write_bytes(b'other')
    os.utime(newer, (old_ts, old_ts))
    removed = sb.cleanup_old_backups(str(out_dir), 30)
    assert removed >= 1 and not old.exists()
    assert newer.exists()
    with pytest.raises(sb.BackupError):
        sb.create_backup(str(out_dir), encrypt_password='short',
                         db_config=db_cfg, base_dir=str(base))


def test_split_modules_reexports_and_env_guards():
    import app.utils as u
    from app.blueprints import resources, ai
    assert hasattr(u, 'adapt_courseware_html')
    assert hasattr(u, 'has_dot_segment') and hasattr(u, 'has_win_path_alias')
    assert hasattr(resources, '_merge_chunks_to_file')
    assert hasattr(resources, '_acquire_chunk_task_lock')
    assert hasattr(resources, '_sanitize_lesson_tree')
    assert hasattr(resources, '_invalidate_audience_caches')
    assert hasattr(ai, '_read_limited_json') and hasattr(ai, '_deepseek_root')
    assert hasattr(ai, '_build_diagram_eval_prompt')
    assert hasattr(ai, 'STUDENT_PAGE_ONLY_KEY')
    assert hasattr(ai, '_teacher_ai_config')
    assert len(ai.VISION_MODEL_PRESETS) >= 8
    assert len(ai.IMAGE_MODEL_PRESETS) >= 5
    assert ai._valid_model_name('gpt-4o-mini') and not ai._valid_model_name('bad name')
    assert ai._valid_api_url('https://example.com/v1')
    html, rewritten = ai._parse_chat_images(None)
    assert html == [] and rewritten is None


def test_a11y_templates_and_spa_nav_entries():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    tdir = os.path.join(root, 'templates')
    bad = []
    for name in os.listdir(tdir):
        if not name.endswith('.html'):
            continue
        text = open(os.path.join(tdir, name), encoding='utf-8').read()
        if '</script>script' in text or '</style>style' in text:
            bad.append(name)
    assert bad == []
    base = open(os.path.join(tdir, 'base.html'), encoding='utf-8').read()
    assert 'href="/app"' in base and '/teacher/analysis_review' in base
    header = open(os.path.join(root, 'frontend', 'components', 'AppHeader.js'),
                  encoding='utf-8').read()
    for link in ('/student/wrong-questions', '/student/knowledge',
                 '/student/homework', '/notifications',
                 '/admin/health', '/admin/plugins', '/admin/announcements'):
        assert link in header
    exam_take = open(os.path.join(root, 'frontend', 'views', 'ExamTake.js'),
                     encoding='utf-8').read()
    assert 'answer-behavior' in exam_take and 'confidence' in exam_take
    online = open(os.path.join(tdir, 'online_exam.html'),
                  encoding='utf-8').read()
    assert 'answer-behavior' in online and 'initBehavior' in online
