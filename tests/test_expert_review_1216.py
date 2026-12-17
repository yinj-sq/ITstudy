# -*- coding: utf-8 -*-
"""专家复评回归（2026-12-16）：修复项是否真正达成目标。

覆盖：SPA 严格 CSP、删题/删教师清理、解析复核队列隔离、答题行为教师端展示、
导出 Excel 公式注入、定时备份安全、无障碍标签质量、问卷必答按题、缓存降级。
"""
import os
import pathlib
import uuid
import zipfile

import pytest
from openpyxl import load_workbook

from app import create_app
from app.extensions import db
from app.models import (AnswerBehavior, Class, Exam, ExamAttempt, Question, QuestionAnalysisReview, QuestionBasketItem,
                        Result, Student, Teacher)

ROOT = pathlib.Path(__file__).resolve().parent.parent
CSRF = 'expert-rev-csrf'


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


def test_spa_root_uses_strict_csp_without_unsafe_inline(app):
    c = app.test_client()
    resp = c.get('/app/', follow_redirects=True)
    assert resp.status_code == 200
    policy = resp.headers.get('Content-Security-Policy', '')
    # script-src/style-src 保持严格（nonce，无 unsafe-inline）；全策略内
    # 的 style-src-attr 'unsafe-inline' 为有意放宽：平台 JS（ai-chat 面板、
    # 课件 bridge）在 innerHTML 中携带动态 style 属性，静态哈希白名单无法
    # 覆盖，且仅影响外观（见 app/__init__.py CSP 构造）。
    script_src = policy.split('script-src ', 1)[1].split(';', 1)[0]
    style_src = policy.split('style-src ', 1)[1].split(';', 1)[0]
    assert "'unsafe-inline'" not in script_src
    assert "'unsafe-inline'" not in style_src
    assert "'nonce-" in policy and "'unsafe-eval'" in policy


def test_migrations_env_keeps_existing_loggers():
    src = (ROOT / 'migrations' / 'env.py').read_text(encoding='utf-8')
    assert 'disable_existing_loggers=False' in src


def test_question_delete_cleans_v34_tables_html_and_api(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__er_cls_{sfx}')
        stu = Student(name='清理学生', student_number=f'__er_s_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, stu])
        db.session.flush()
        stu.class_id = cls.id
        exam = Exam(name=f'__er_exam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=60)
        db.session.add(exam)
        db.session.flush()
        q1 = Question(question_type='single', content=f'批量删题 {sfx}',
                      options='A.甲|B.乙', answer='A', score=5)
        q2 = Question(question_type='single', content=f'API删题 {sfx}',
                      options='A.甲|B.乙', answer='A', score=5)
        db.session.add_all([q1, q2])
        db.session.flush()
        db.session.add_all([
            AnswerBehavior(student_id=stu.id, exam_id=exam.id,
                           question_id=q1.id, elapsed_ms=100),
            QuestionAnalysisReview(question_id=q1.id,
                                   proposed_analysis='草稿'),
            QuestionBasketItem(owner_type='admin', owner_id=1,
                               question_id=q1.id),
            AnswerBehavior(student_id=stu.id, exam_id=exam.id,
                           question_id=q2.id, elapsed_ms=100),
            QuestionAnalysisReview(question_id=q2.id,
                                   proposed_analysis='草稿'),
            QuestionBasketItem(owner_type='admin', owner_id=1,
                               question_id=q2.id),
        ])
        db.session.commit()
        ids = {'exam': exam.id, 'stu': stu.id, 'cls': cls.id,
               'q1': q1.id, 'q2': q2.id}
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        resp = _post(admin, '/admin/questions/batch_delete',
                     {'question_ids': [str(ids['q1'])]})
        assert resp.status_code in (302, 303)
        api = admin.delete(f'/api/questions/{ids["q2"]}',
                           headers={'X-CSRFToken': CSRF})
        assert api.status_code == 200 and api.get_json()['success']
        with app.app_context():
            assert db.session.get(Question, ids['q1']) is None
            assert db.session.get(Question, ids['q2']) is None
            for qid in (ids['q1'], ids['q2']):
                assert AnswerBehavior.query.filter_by(question_id=qid).count() == 0
                assert QuestionAnalysisReview.query.filter_by(question_id=qid).count() == 0
                assert QuestionBasketItem.query.filter_by(question_id=qid).count() == 0
    finally:
        with app.app_context():
            for qid in (ids['q1'], ids['q2']):
                AnswerBehavior.query.filter_by(question_id=qid).delete(
                    synchronize_session=False)
                QuestionAnalysisReview.query.filter_by(question_id=qid).delete(
                    synchronize_session=False)
                QuestionBasketItem.query.filter_by(question_id=qid).delete(
                    synchronize_session=False)
                Question.query.filter_by(id=qid).delete(synchronize_session=False)
            ExamAttempt.query.filter_by(exam_id=ids['exam']).delete(
                synchronize_session=False)
            Exam.query.filter_by(id=ids['exam']).delete(synchronize_session=False)
            Student.query.filter_by(id=ids['stu']).delete(synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(synchronize_session=False)
            db.session.commit()


def test_teacher_delete_detaches_exams_questions_and_basket(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        teacher = Teacher(username=f'__er_t_{sfx}', display_name='待删教师')
        teacher.set_password('pass123456')
        db.session.add(teacher)
        db.session.flush()
        exam = Exam(name=f'__er_texam_{sfx}', teacher_id=teacher.id,
                    exam_mode='exam', is_active=True, is_visible=True,
                    is_enabled=False, duration=60)
        q = Question(question_type='single', content=f'教师私题 {sfx}',
                     options='A.甲|B.乙', answer='A', score=5,
                     owner_teacher_id=teacher.id)
        db.session.add_all([exam, q])
        db.session.flush()
        db.session.add(QuestionBasketItem(owner_type='teacher',
                                          owner_id=teacher.id, question_id=q.id))
        db.session.commit()
        ids = {'t': teacher.id, 'e': exam.id, 'q': q.id}
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        resp = _post(admin, '/admin/teacher_account',
                     {'action': 'delete', 'teacher_id': str(ids['t'])})
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert db.session.get(Teacher, ids['t']) is None
            assert db.session.get(Exam, ids['e']).teacher_id is None
            assert db.session.get(Question, ids['q']).owner_teacher_id is None
            assert QuestionBasketItem.query.filter_by(
                owner_type='teacher', owner_id=ids['t']).count() == 0
    finally:
        with app.app_context():
            QuestionBasketItem.query.filter_by(question_id=ids['q']).delete(
                synchronize_session=False)
            Question.query.filter_by(id=ids['q']).delete(synchronize_session=False)
            Exam.query.filter_by(id=ids['e']).delete(synchronize_session=False)
            db.session.commit()


def test_analysis_review_queue_isolated_between_teachers(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        t1 = Teacher(username=f'__er_r1_{sfx}', display_name='复核一')
        t2 = Teacher(username=f'__er_r2_{sfx}', display_name='复核二')
        for t in (t1, t2):
            t.set_password('pass123456')
        db.session.add_all([t1, t2])
        db.session.flush()
        q1 = Question(question_type='single', content=f'教师一题目 {sfx}',
                      options='A.甲|B.乙', answer='A', score=5,
                      owner_teacher_id=t1.id)
        q2 = Question(question_type='single', content=f'教师二题目 {sfx}',
                      options='A.甲|B.乙', answer='A', score=5,
                      owner_teacher_id=t2.id)
        db.session.add_all([q1, q2])
        db.session.flush()
        db.session.add_all([
            QuestionAnalysisReview(question_id=q1.id, proposed_analysis='解析一'),
            QuestionAnalysisReview(question_id=q2.id, proposed_analysis='解析二'),
        ])
        db.session.commit()
        ids = {'t1': t1.id, 't2': t2.id, 'q1': q1.id, 'q2': q2.id}
    try:
        c1 = _client(app, is_teacher=True, teacher_id=ids['t1'],
                     teacher_name='复核一', teacher_mode='edit')
        html = c1.get('/teacher/analysis_review').get_data(as_text=True)
        assert f'教师一题目 {sfx}' in html
        assert f'教师二题目 {sfx}' not in html
        assert '解析二' not in html
        admin = _client(app, is_admin=True, admin_name='管理员')
        admin_html = admin.get('/teacher/analysis_review').get_data(as_text=True)
        assert f'教师一题目 {sfx}' in admin_html
        assert f'教师二题目 {sfx}' in admin_html
    finally:
        with app.app_context():
            QuestionAnalysisReview.query.filter(
                QuestionAnalysisReview.question_id.in_(
                    [ids['q1'], ids['q2']])).delete(synchronize_session=False)
            Question.query.filter(Question.id.in_(
                [ids['q1'], ids['q2']])).delete(synchronize_session=False)
            Teacher.query.filter(Teacher.id.in_(
                [ids['t1'], ids['t2']])).delete(synchronize_session=False)
            db.session.commit()


def test_grading_detail_shows_answer_behavior(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__er_gcls_{sfx}')
        stu = Student(name='行为展示学生', student_number=f'__er_gs_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, stu])
        db.session.flush()
        stu.class_id = cls.id
        exam = Exam(name=f'__er_gexam_{sfx}', exam_mode='exam',
                    is_active=True, is_visible=True, is_enabled=True,
                    duration=60)
        q = Question(question_type='short_answer', content=f'行为展示题 {sfx}',
                     answer='参考答案', score=10)
        db.session.add_all([exam, q])
        db.session.flush()
        res = Result(student_id=stu.id, exam_id=exam.id, exam_mode='exam',
                     answers='{}', scores='{}', total_score=0,
                     grading_status='auto_graded')
        db.session.add(res)
        db.session.flush()
        db.session.add(AnswerBehavior(
            student_id=stu.id, exam_id=exam.id, question_id=q.id,
            elapsed_ms=65000, modify_count=3, confidence=4))
        db.session.commit()
        ids = {'e': exam.id, 'r': res.id, 'q': q.id, 's': stu.id, 'c': cls.id}
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        resp = admin.get(f'/admin/grading/{ids["e"]}/{ids["r"]}')
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert '答题行为参考' in html
        assert f'行为展示题 {sfx}' in html
        assert '65' in html and '>4<' in html
    finally:
        with app.app_context():
            AnswerBehavior.query.filter_by(exam_id=ids['e']).delete(
                synchronize_session=False)
            Result.query.filter_by(id=ids['r']).delete(synchronize_session=False)
            Question.query.filter_by(id=ids['q']).delete(synchronize_session=False)
            Exam.query.filter_by(id=ids['e']).delete(synchronize_session=False)
            Student.query.filter_by(id=ids['s']).delete(synchronize_session=False)
            Class.query.filter_by(id=ids['c']).delete(synchronize_session=False)
            db.session.commit()


def test_xlsx_export_escapes_formula_injection():
    from app.blueprints.questions import _export_questions_xlsx_bytes
    q = Question(question_type='single', content='=cmd|calc!A1',
                 options='+A|@B', answer='-1', score=5,
                 analysis='=SUM(A1)')
    out, exported, skipped = _export_questions_xlsx_bytes([q])
    assert exported == 1 and skipped == 0
    wb = load_workbook(out)
    ws = wb.worksheets[0]
    for col in (2, 3, 4, 5):
        assert ws.cell(2, col).value.startswith("'")
        assert ws.cell(2, col).data_type != 'f'


def test_scheduled_backup_no_plaintext_residue_and_unique_names(tmp_path, monkeypatch):
    from app.services import scheduled_backup as sb
    from app.services.backup_crypto import decrypt_file
    base = tmp_path / 'base'
    for rel in ('static/uploads/demo', 'static/homework/h1',
                'static/submissions/s1', 'static/question_img'):
        (base / rel).mkdir(parents=True)
    (base / 'static/uploads/demo/a.txt').write_text('u', encoding='utf-8')
    (base / 'static/homework/h1/b.txt').write_text('h', encoding='utf-8')
    (base / 'static/submissions/s1/c.txt').write_text('s', encoding='utf-8')
    (base / 'static/question_img/d.txt').write_text('q', encoding='utf-8')

    def fake_dump(dump_path, db_config, pg_dump_path=None, timeout=600):
        with open(dump_path, 'wb') as f:
            f.write(b'-- dump\n')
        return dump_path

    monkeypatch.setattr(sb, 'run_pg_dump', fake_dump)
    out_dir = tmp_path / 'backups'
    db_cfg = {'host': '127.0.0.1', 'port': 5432, 'name': 'itstudy_test',
              'user': 'u', 'password': 'p'}
    import datetime
    # 口令过短：不产生任何备份/明文文件
    with pytest.raises(sb.BackupError):
        sb.create_backup(str(out_dir), encrypt_password='short',
                         db_config=db_cfg, base_dir=str(base))
    assert not out_dir.exists() or not list(out_dir.iterdir())
    t = datetime.datetime(2026, 12, 16, 10, 0, 0)
    p1 = sb.create_backup(str(out_dir), include_uploads=True,
                          db_config=db_cfg, base_dir=str(base), now=t)
    p2 = sb.create_backup(str(out_dir), include_uploads=True,
                          db_config=db_cfg, base_dir=str(base), now=t)
    assert p1 != p2 and os.path.isfile(p1) and os.path.isfile(p2)
    with zipfile.ZipFile(p1) as zf:
        names = set(zf.namelist())
        assert {'backup.sql', 'uploads/demo/a.txt', 'homework/h1/b.txt',
                'submissions/s1/c.txt', 'question_img/d.txt'} <= names
    enc = sb.create_backup(str(out_dir), encrypt_password='passw0rd!',
                           db_config=db_cfg, base_dir=str(base))
    assert enc.endswith('.zip.enc')
    assert not list(out_dir.glob('.itstudy_backup_work_*'))
    with pytest.raises(Exception):
        decrypt_file(enc, enc, 'passw0rd!')


def test_accessibility_labels_repaired():
    bad = []
    for p in (ROOT / 'templates').glob('*.html'):
        text = p.read_text(encoding='utf-8', errors='ignore')
        if 'aria-label="输入项' in text:
            bad.append(p.name)
    assert not bad
    assert '输入项' not in (ROOT / 'templates' / 'admin_exams.html').read_text(
        encoding='utf-8')
    admin_exams = (ROOT / 'frontend' / 'views' / 'AdminExams.js').read_text(
        encoding='utf-8')
    assert ':aria-label="newMode' in admin_exams
    qf = (ROOT / 'frontend' / 'views' / 'AdminQuestionForm.js').read_text(
        encoding='utf-8')
    assert ':aria-label="answerPlaceholder' in qf
    # 同题型多题必答按题索引（隐藏 0/1 字段）而不再用题型值
    editor = (ROOT / 'templates' / 'survey_editor.html').read_text(encoding='utf-8')
    assert 'class="sq-required-value"' in editor and 'syncRequired' in editor


def test_survey_required_flags_are_per_question(app):
    from app.blueprints.surveys import _parse_question_form
    with app.test_request_context('/x', method='POST', data={
            'q_type': ['radio', 'radio'],
            'q_title': ['第一题', '第二题'],
            'q_options': ['甲\n乙', '甲\n乙'],
            'q_rows': ['', ''],
            'q_required': ['1', '0']}):
        questions, err = _parse_question_form()
    assert err is None and len(questions) == 2
    assert questions[0]['required'] is True
    assert questions[1]['required'] is False
    # 旧格式（按题型值）继续兼容
    with app.test_request_context('/x', method='POST', data={
            'q_type': ['radio', 'text'],
            'q_title': ['单选', '文本'],
            'q_options': ['甲\n乙', ''],
            'q_rows': ['', ''],
            'q_required': ['radio']}):
        questions, err = _parse_question_form()
    assert err is None and questions[0]['required'] is True
    assert questions[1]['required'] is False


def test_resilient_cache_falls_back_on_backend_error(app):
    from app.extensions import cache
    with app.app_context():
        cache.set('__er_fallback', 'ok', timeout=60)
        backend = cache.cache
        orig_get = backend.get
        orig_set = backend.set

        def boom(*a, **k):
            raise ConnectionError('redis down')
        backend.get = boom
        backend.set = boom
        try:
            # 后端整体异常时读写都回退本地缓存而不是抛出 500
            assert cache.get('__er_missing_key') is None
            cache.set('__er_fallback_2', 'v', timeout=60)
            assert cache.get('__er_fallback_2') == 'v'
        finally:
            backend.get = orig_get
            backend.set = orig_set
            cache.delete('__er_fallback_2')
