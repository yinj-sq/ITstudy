# -*- coding: utf-8 -*-
"""用户反馈修复回归（2026-12-16）：AI 解析 400 兼容、自动组卷管理员公共题库、护眼课堂大屏。"""
import types

from app.blueprints import ai as ai_mod


class _FakeResp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body if isinstance(body, bytes) else str(body).encode('utf-8')
        self.closed = False

    def iter_content(self, chunk_size=4096):
        yield self._body

    def close(self):
        self.closed = True


def test_extract_ai_error_message_handles_string_and_text():
    assert ai_mod._extract_ai_error_message(
        _FakeResp(400, '{"error":"max_tokens invalid"}'), 5, 'fallback') == 'max_tokens invalid'
    assert ai_mod._extract_ai_error_message(
        _FakeResp(400, '{"error":{"message":"unsupported"}}'), 5, 'fallback') == 'unsupported'
    assert ai_mod._extract_ai_error_message(
        _FakeResp(400, '{"message":"bad request"}'), 5, 'fallback') == 'bad request'
    assert ai_mod._extract_ai_error_message(
        _FakeResp(400, '<html>bad gateway</html>'), 5, 'fallback').startswith('<html>')
    assert ai_mod._extract_ai_error_message(
        _FakeResp(400, ''), 5, 'fallback') == 'fallback'


def test_call_chat_retries_400_with_compatible_parameters(monkeypatch):
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append({'method': method, 'url': url, 'json': kwargs.get('json')})
        if len(calls) == 1:
            return _FakeResp(400, '{"error":{"message":"Unsupported parameter: '
                                  "'max_tokens' is not supported with this model. "
                                  'Use \'max_completion_tokens\' instead."}}')
        return _FakeResp(200, '{"choices":[{"message":{"content":"解析内容"},'
                              '"finish_reason":"stop"}]}')

    monkeypatch.setattr(ai_mod, '_safe_ai_request', fake_request)
    ok, content, status, stop, meta = ai_mod._call_chat(
        'openai', 'k', 'https://api.example.com/v1', 'gpt-5.2',
        [{'role': 'user', 'content': 'hi'}], 512, 0.3)
    assert ok and content == '解析内容' and status == 200
    assert len(calls) == 2
    assert calls[0]['json']['max_tokens'] == 512
    assert 'max_tokens' not in calls[1]['json']
    assert calls[1]['json']['max_completion_tokens'] == 512


def test_compat_retry_payload_removes_unsupported_temperature():
    p = ai_mod._compat_retry_payload(
        {'model': 'm', 'temperature': 0.3, 'max_tokens': 100},
        'Unsupported value: temperature does not support 0.3. Only the default (1) is supported.')
    assert p is not None and 'temperature' not in p
    assert p['max_tokens'] == 100


def test_analysis_generation_mirrors_chat_config(monkeypatch):
    from app.services import analysis_review
    monkeypatch.setattr(ai_mod, '_resolve_effective_config', lambda: (
        True, {
            'provider': 'openai', 'api_key': 'k',
            'api_url': 'https://api.deepseek.com/v1', 'model': 'deepseek-flash',
            'max_tokens': 2048, 'temperature': 0.7,
            'needs_dns_pinning': False, 'vision_enabled': False,
        }, 200))
    seen = {}

    def fake_call(*args, **kwargs):
        seen['args'] = args
        seen['kwargs'] = kwargs
        return True, 'AI解析草稿'

    monkeypatch.setattr(analysis_review, '_ai_call', fake_call)
    q = types.SimpleNamespace(content='1+1=?', options='A.1|B.2',
                              answer='B', question_type='single')
    ok, content = analysis_review.generate_ai_analysis(q)
    assert ok and content == 'AI解析草稿'
    assert seen['args'][5] == 2048
    assert seen['args'][6] == 0.7
    ds = seen['kwargs']['deepseek_options']
    assert ds and ds.get('enabled') and ds.get('safety') is True
    assert ds.get('web_search') is False and ds.get('read_url') is False


def test_teacher_auto_compose_has_admin_public_bank():
    from app.services.auto_compose import available_sources
    teacher_sources = {k for k, _ in available_sources(teacher_id=123)}
    admin_sources = {k for k, _ in available_sources(teacher_id=None)}
    assert 'admin_bank' in teacher_sources
    assert 'admin_bank' in admin_sources
    assert 'personal' not in admin_sources


def test_classroom_eye_theme_css_rules_present():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    theme = (root / 'static' / 'css' / 'theme.css').read_text(encoding='utf-8')
    assert 'html[data-itstudy-theme="eye"] .dropdown-menu-dark' in theme
    classroom = (root / 'templates' / 'admin_classroom.html').read_text(encoding='utf-8')
    assert 'html[data-itstudy-theme="eye"] body' in classroom
    assert 'opacity: 0.9' in classroom
    assert '#settingsModal .form-control' in classroom


def test_teacher_manual_compose_personal_and_admin_public_bank():
    """教师手动组卷：新建空白试卷、题库仅限个人+管理员公共、可加题/移除/排序、不可加他人题。"""
    import uuid

    from app import create_app
    from app.extensions import db
    from app.models import Exam, ExamQuestion, Question, Teacher

    app = create_app()
    sfx = uuid.uuid4().hex[:8]
    csrf = 'manual-compose-csrf'
    with app.app_context():
        t1 = Teacher(username=f'__mc_t1_{sfx}', display_name='组卷教师一')
        t2 = Teacher(username=f'__mc_t2_{sfx}', display_name='组卷教师二')
        for t in (t1, t2):
            t.set_password('pass123456')
        db.session.add_all([t1, t2])
        db.session.flush()
        q_own1 = Question(question_type='single', content=f'个人题一 {sfx}',
                          options='A.甲|B.乙', answer='A', score=5,
                          owner_teacher_id=t1.id)
        q_own2 = Question(question_type='single', content=f'个人题二 {sfx}',
                          options='A.甲|B.乙', answer='B', score=5,
                          owner_teacher_id=t1.id)
        q_admin = Question(question_type='single', content=f'公共题 {sfx}',
                           options='A.甲|B.乙', answer='A', score=5,
                           owner_teacher_id=None, is_builtin=False)
        q_builtin = Question(question_type='single', content=f'内置题 {sfx}',
                             options='A.甲|B.乙', answer='A', score=5,
                             owner_teacher_id=None, is_builtin=True)
        q_other = Question(question_type='single', content=f'他人题 {sfx}',
                           options='A.甲|B.乙', answer='A', score=5,
                           owner_teacher_id=t2.id)
        db.session.add_all([q_own1, q_own2, q_admin, q_builtin, q_other])
        db.session.commit()
        ids = {'t1': t1.id, 't2': t2.id, 'own1': q_own1.id, 'own2': q_own2.id,
               'admin': q_admin.id, 'builtin': q_builtin.id, 'other': q_other.id}
    exam_id = None
    try:
        c = app.test_client()
        with c.session_transaction() as sess:
            sess.update(is_teacher=True, teacher_id=ids['t1'],
                        teacher_name='组卷教师一', teacher_mode='edit',
                        csrf_token=csrf)
        # 新建空白试卷
        r = c.post('/teacher/exams/create',
                   data={'name': f'手动组卷卷 {sfx}', 'exam_mode': 'exam',
                         'duration': '45', 'csrf_token': csrf},
                   headers={'X-CSRFToken': csrf})
        assert r.status_code in (302, 303)
        with app.app_context():
            exam = Exam.query.filter_by(name=f'手动组卷卷 {sfx}').first()
            assert exam and exam.teacher_id == ids['t1']
            exam_id = exam.id
        # 组卷页与数据接口
        page = c.get(f'/teacher/exams/{exam_id}/compose')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert f'组卷：手动组卷卷 {sfx}' in html
        assert '/teacher/compose/questions' in html
        # 题库范围：本人个人题 + 管理员公共题，不含内置题和他人题
        bank = c.get('/teacher/compose/questions?page=1&page_size=50').get_json()
        assert bank['success']
        bank_ids = {q['id'] for q in bank['data']}
        assert {ids['own1'], ids['own2'], ids['admin']} <= bank_ids
        assert ids['builtin'] not in bank_ids and ids['other'] not in bank_ids
        # 加题：个人题 + 管理员公共题
        add = c.post(f'/teacher/exams/{exam_id}/compose/add',
                     json={'question_ids': [ids['own1'], ids['admin']]},
                     headers={'X-CSRFToken': csrf})
        assert add.status_code == 200 and add.get_json()['success']
        assert add.get_json()['data']['question_count'] == 2
        # 拒绝他人题
        deny = c.post(f'/teacher/exams/{exam_id}/compose/add',
                      json={'question_ids': [ids['other']]},
                      headers={'X-CSRFToken': csrf})
        assert deny.status_code == 403 and not deny.get_json()['success']
        # 组内排序 + 移除
        order = c.post(f'/teacher/exams/{exam_id}/compose/reorder',
                       json={'order': [ids['admin'], ids['own1']]},
                       headers={'X-CSRFToken': csrf})
        assert order.status_code == 200 and order.get_json()['success']
        seq = {q['id']: q['seq'] for q in order.get_json()['data']['questions']}
        assert seq[ids['admin']] < seq[ids['own1']]
        rem = c.post(f'/teacher/exams/{exam_id}/compose/remove',
                     json={'question_id': ids['own1']},
                     headers={'X-CSRFToken': csrf})
        assert rem.status_code == 200 and rem.get_json()['success']
        assert rem.get_json()['data']['question_count'] == 1
        # 其他教师无法访问该试卷组卷页/接口
        c2 = app.test_client()
        with c2.session_transaction() as sess:
            sess.update(is_teacher=True, teacher_id=ids['t2'],
                        teacher_name='组卷教师二', teacher_mode='edit',
                        csrf_token=csrf)
        assert c2.get(f'/teacher/exams/{exam_id}/compose').status_code == 403
        assert c2.post(f'/teacher/exams/{exam_id}/compose/add',
                       json={'question_ids': [ids['other']]},
                       headers={'X-CSRFToken': csrf}).status_code == 403
    finally:
        with app.app_context():
            if exam_id:
                ExamQuestion.query.filter_by(exam_id=exam_id).delete(
                    synchronize_session=False)
                Exam.query.filter_by(id=exam_id).delete(
                    synchronize_session=False)
            Question.query.filter(Question.id.in_(
                [ids['own1'], ids['own2'], ids['admin'], ids['builtin'],
                 ids['other']])).delete(synchronize_session=False)
            Teacher.query.filter(Teacher.id.in_(
                [ids['t1'], ids['t2']])).delete(synchronize_session=False)
            db.session.commit()


def test_spa_uses_precompiled_tailwind_and_strict_csp():
    """SPA 使用本地预编译 Tailwind CSS，不再运行时注入 <style>（严格 CSP 下样式有效）。"""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    html = (root / 'frontend' / 'index.html').read_text(encoding='utf-8')
    assert '/static/css/spa-tailwind.css' in html
    assert "tryLoadByType('tailwind')" not in html
    css = (root / 'static' / 'css' / 'spa-tailwind.css').read_text(encoding='utf-8')
    assert len(css) > 8000
    assert '.flex{' in css and '.bg-blue-600{' in css
    assert r'md\:hidden' in css and '.list-none{' in css
    assert r'.max-h-\[300px\]' in css
    from app import create_app
    resp = create_app().test_client().get('/app/')
    policy = resp.headers.get('Content-Security-Policy', '')
    # script-src/style-src 严格无 unsafe-inline；style-src-attr 的
    # 'unsafe-inline' 为有意放宽（JS innerHTML 动态 style 无法静态哈希）
    script_src = policy.split('script-src ', 1)[1].split(';', 1)[0]
    style_src = policy.split('style-src ', 1)[1].split(';', 1)[0]
    assert "'unsafe-inline'" not in script_src
    assert "'unsafe-inline'" not in style_src
    assert "style-src 'self' 'nonce-" in policy


def test_admin_public_bank_clarified_in_admin_and_teacher_ui():
    root = __import__('pathlib').Path(__file__).resolve().parent.parent
    admin_tpl = (root / 'templates' / 'admin_questions.html').read_text(encoding='utf-8')
    assert '管理员公共题库（教师组卷可用）' in admin_tpl
    assert '管理员公共题库</span>' in admin_tpl
    assert '教师个人' in admin_tpl
    compose = (root / 'templates' / 'admin_exam_compose.html').read_text(encoding='utf-8')
    assert '全部来源（个人 + 管理员公共）' in compose
    assert '管理员公共题库' in compose and '我的个人题库' in compose
    auto_tpl = (root / 'templates' / 'auto_compose.html').read_text(encoding='utf-8')
    assert '管理员公共题库」= 管理员在「题库管理」中创建的公共题目' in auto_tpl
    assert 'source_counts' in auto_tpl


def test_katex_uses_mathml_output_and_quiz_selects_have_placeholders():
    root = __import__('pathlib').Path(__file__).resolve().parent.parent
    for name in ('builtin_bank_browse.html', 'builtin_bank_exam_view.html',
                 'online_exam.html', 'result.html', 'teacher_builtin_bank.html'):
        text = (root / 'templates' / name).read_text(encoding='utf-8')
        assert "renderMathInElement(el, {output: 'mathml'" in text, name
    quiz_tpl = (root / 'templates' / 'admin_quiz_results.html').read_text(encoding='utf-8')
    assert quiz_tpl.count('<option value="" disabled selected>正在加载…</option>') == 2
    quiz_js = (root / 'static' / 'js' / 'quiz_analysis.js').read_text(encoding='utf-8')
    assert '暂无可分析数据' in quiz_js and '暂无逐题数据' in quiz_js


def test_admin_students_csp_header_small_with_many_rows_and_no_dynamic_inline_handlers():
    """学生信息页 20 行时 CSP 头仍保持精简（避免反向代理头部上限导致 502）。"""
    import uuid

    from app import create_app
    from app.extensions import db
    from app.models import Student

    app = create_app()
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        rows = [Student(name=f'__csp_s_{i}_{sfx}',
                        student_number=f'__csp_{sfx}_{i:03d}',
                        student_class='', is_activated=True,
                        has_changed_password=False)
                for i in range(20)]
        db.session.add_all(rows)
        db.session.commit()
        ids = [r.id for r in rows]
        assert len(ids) == 20
    try:
        c = app.test_client()
        with c.session_transaction() as sess:
            sess.update(is_admin=True, admin_name='管理员')
        resp = c.get('/admin/students')
        assert resp.status_code == 200
        policy = resp.headers.get('Content-Security-Policy', '')
        assert len(policy) < 3500, f'CSP 头过长: {len(policy)}'
        assert policy.count("'sha256-") < 40
        html = resp.get_data(as_text=True)
        assert 'onclick="editStudent(this)"' in html
        assert 'data-student-id=' in html
        assert "editStudent({{" not in html
    finally:
        with app.app_context():
            Student.query.filter(Student.id.in_(ids)).delete(
                synchronize_session=False)
            db.session.commit()
