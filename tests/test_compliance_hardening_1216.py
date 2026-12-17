# -*- coding: utf-8 -*-
"""合规硬缺口回归（2026-12-16）。

覆盖：
- 操作日志清理必须先归档（归档失败不清理），Python 日志清理同样先归档；
- 匿名问卷答卷不再保存 student_id，通过参与回执防重复，切换匿名会脱钩历史答卷；
- 删除学生同步清理 AccountSession / AccountPageView / 匿名回执；按班级与无主轨迹可批量清理；
- 优秀作品公开页姓名脱敏，列表按班级范围过滤；
- GNU GPL v3.0 许可文件、/license 页面与页面页脚标注（插件页面不标 GPL）。
"""
import json
from pathlib import Path
import uuid

import pytest

from app import create_app
from app.extensions import db
from app.models import (AccountPageView, AccountSession, Class,
                        ClassroomSession, LearningActivity, Log, Resource,
                        Student, StudentWork, Survey, SurveyAnswer,
                        SurveyQuestion, SurveyReceipt, Teacher,
                        TeachingSession, teacher_class, resource_share)

CSRF = 'compliance-csrf'
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope='module')
def app():
    return create_app()


def _client(app, **sess):
    client = app.test_client()
    with client.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return client


def _post(client, path, data=None):
    data = dict(data or {})
    data.setdefault('csrf_token', CSRF)
    return client.post(path, data=data, headers={'X-CSRFToken': CSRF})


# ── 1. 审计日志归档后清理 ──────────────────────────────────────────────

def test_clear_logs_archives_before_delete(app, tmp_path, monkeypatch):
    from app.blueprints import logs as logs_mod
    archive_dir = tmp_path / 'archives'
    monkeypatch.setattr(logs_mod, '_audit_archive_dir', lambda: str(archive_dir))
    marker = f'归档测试_{uuid.uuid4().hex[:8]}'
    with app.app_context():
        db.session.add(Log(user_id=7, user_type='admin', action='测试操作',
                           detail=marker))
        db.session.commit()
    admin = _client(app, is_admin=True, admin_name='管理员')
    resp = _post(admin, '/admin/logs/clear')
    assert resp.status_code in (302, 303)
    files = list(archive_dir.glob('audit_archive_*.jsonl'))
    assert len(files) == 1
    archived = [json.loads(line) for line in
                files[0].read_text(encoding='utf-8').splitlines() if line.strip()]
    assert any(item['detail'] == marker for item in archived)
    with app.app_context():
        rows = Log.query.all()
        assert len(rows) == 1
        assert rows[0].action == '清除日志'
        assert 'backups/logs/' in (rows[0].detail or '')


def test_clear_logs_aborts_when_archive_fails(app, monkeypatch):
    from app.blueprints import logs as logs_mod
    marker = f'归档失败保留_{uuid.uuid4().hex[:8]}'
    with app.app_context():
        db.session.add(Log(user_id=7, user_type='admin', action='测试操作',
                           detail=marker))
        db.session.commit()

    def boom(_records, _prefix):
        raise OSError('disk full')
    monkeypatch.setattr(logs_mod, '_write_archive_jsonl', boom)
    admin = _client(app, is_admin=True, admin_name='管理员')
    resp = _post(admin, '/admin/logs/clear')
    assert resp.status_code in (302, 303)
    with app.app_context():
        assert Log.query.filter_by(detail=marker).first() is not None


def test_clear_python_logs_archives_removed_lines(app, tmp_path, monkeypatch):
    from app.blueprints import logs as logs_mod
    log_dir = tmp_path / 'logs'
    log_dir.mkdir()
    archive_dir = tmp_path / 'archives'
    (log_dir / 'app.log').write_text(
        '2026-12-16 [INFO] 普通审计行\n'
        '2026-12-16 [INFO] Python填空题 评分结果: 1\n',
        encoding='utf-8')
    monkeypatch.setattr(logs_mod, '_log_dir', lambda: str(log_dir))
    monkeypatch.setattr(logs_mod, '_audit_archive_dir', lambda: str(archive_dir))
    admin = _client(app, is_admin=True, admin_name='管理员')
    resp = _post(admin, '/admin/python_logs/clear')
    assert resp.status_code in (302, 303)
    remaining = (log_dir / 'app.log').read_text(encoding='utf-8')
    assert '普通审计行' in remaining and 'Python填空题' not in remaining
    files = list(archive_dir.glob('python_log_archive_*.jsonl'))
    assert len(files) == 1
    archived = [json.loads(line) for line in
                files[0].read_text(encoding='utf-8').splitlines() if line.strip()]
    assert any('Python填空题' in item['line'] for item in archived)


# ── 2. 匿名问卷真匿名 ──────────────────────────────────────────────────

def _survey_setup(app, sfx):
    with app.app_context():
        cls = Class(name=f'__cmp_cls_{sfx}')
        teacher = Teacher(username=f'__cmp_t_{sfx}', display_name='合规教师')
        teacher.set_password('pass123456')
        stu = Student(name='张三丰', student_number=f'__cmp_s_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, teacher, stu])
        db.session.flush()
        stu.class_id = cls.id
        teacher.classes.append(cls)
        res = Resource(title=f'__cmp_res_{sfx}', url='',
                       show_in_student=True, show_in_classroom=True,
                       creator_type='teacher', creator_teacher_id=teacher.id,
                       creator_name=teacher.display_name)
        db.session.add(res)
        db.session.flush()
        db.session.add(ClassroomSession(class_id=cls.id, is_active=True))
        db.session.add(TeachingSession(
            resource_id=res.id, teacher_id=teacher.id,
            teacher_name=teacher.display_name, class_id=cls.id,
            status='active'))
        db.session.commit()
        from app.blueprints.auth import invalidate_active_class_cache
        invalidate_active_class_cache()
        return {'cls': cls.id, 'teacher': teacher.id, 'stu': stu.id,
                'res': res.id}


def _survey_cleanup(app, ids, survey_ids):
    with app.app_context():
        if survey_ids:
            SurveyReceipt.query.filter(
                SurveyReceipt.survey_id.in_(survey_ids)).delete(
                    synchronize_session=False)
            SurveyAnswer.query.filter(
                SurveyAnswer.survey_id.in_(survey_ids)).delete(
                    synchronize_session=False)
            SurveyQuestion.query.filter(
                SurveyQuestion.survey_id.in_(survey_ids)).delete(
                    synchronize_session=False)
            Survey.query.filter(Survey.id.in_(survey_ids)).delete(
                synchronize_session=False)
        if ids.get('res'):
            TeachingSession.query.filter_by(resource_id=ids['res']).delete(
                synchronize_session=False)
            db.session.execute(resource_share.delete().where(
                resource_share.c.resource_id == ids['res']))
            Resource.query.filter_by(id=ids['res']).delete(
                synchronize_session=False)
        if ids.get('teacher'):
            db.session.execute(teacher_class.delete().where(
                teacher_class.c.teacher_id == ids['teacher']))
            Teacher.query.filter_by(id=ids['teacher']).delete(
                synchronize_session=False)
        if ids.get('stu'):
            Student.query.filter_by(id=ids['stu']).delete(
                synchronize_session=False)
        if ids.get('cls'):
            ClassroomSession.query.filter_by(class_id=ids['cls']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
        db.session.commit()


def test_anonymous_survey_does_not_store_student_id(app):
    sfx = uuid.uuid4().hex[:8]
    ids = _survey_setup(app, sfx)
    survey_ids = []
    try:
        with app.app_context():
            survey = Survey(resource_id=ids['res'], title=f'匿名问卷_{sfx}',
                            status='published', is_anonymous=True)
            survey2 = Survey(resource_id=ids['res'], title=f'实名问卷_{sfx}',
                             status='published', is_anonymous=False)
            db.session.add_all([survey, survey2])
            db.session.flush()
            q1 = SurveyQuestion(survey_id=survey.id, q_type='text',
                                title='意见', required=False)
            q2 = SurveyQuestion(survey_id=survey2.id, q_type='text',
                                title='意见', required=False)
            db.session.add_all([q1, q2])
            db.session.commit()
            survey_ids = [survey.id, survey2.id]
            anon_sid, real_sid = survey.id, survey2.id
            q1_id, q2_id = q1.id, q2.id
        stu = _client(app, student_id=ids['stu'], student_name='张三丰')
        resp = _post(stu, f'/study/survey/{anon_sid}', {f'q{q1_id}': '匿名反馈'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            ans = SurveyAnswer.query.filter_by(survey_id=anon_sid).one()
            assert ans.student_id is None
            assert SurveyReceipt.query.filter_by(
                survey_id=anon_sid, student_id=ids['stu']).first() is not None
        page = stu.get(f'/study/survey/{anon_sid}')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '匿名问卷' in html and '我的答卷' not in html
        # 重复提交被回执拦截
        resp = _post(stu, f'/study/survey/{anon_sid}', {f'q{q1_id}': '再填一次'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert SurveyAnswer.query.filter_by(survey_id=anon_sid).count() == 1
        # 实名问卷仍记录学生关联
        resp = _post(stu, f'/study/survey/{real_sid}', {f'q{q2_id}': '实名反馈'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            real_ans = SurveyAnswer.query.filter_by(survey_id=real_sid).one()
            assert real_ans.student_id == ids['stu']
        # 实名问卷切换为匿名：历史答卷脱钩并补参与回执
        teacher = _client(app, is_teacher=True, teacher_id=ids['teacher'],
                          teacher_name='合规教师', teacher_mode='edit')
        form = {
            'title': f'实名问卷_{sfx}', 'description': '', 'is_anonymous': '1',
            'status': 'published',
            'q_type': ['text'], 'q_title': ['意见'], 'q_options': [''],
            'q_rows': [''],
        }
        resp = _post(teacher, f'/teacher/surveys/{real_sid}/edit', form)
        assert resp.status_code in (302, 303)
        with app.app_context():
            real_ans = SurveyAnswer.query.filter_by(survey_id=real_sid).one()
            assert real_ans.student_id is None
            assert SurveyReceipt.query.filter_by(
                survey_id=real_sid, student_id=ids['stu']).first() is not None
    finally:
        _survey_cleanup(app, ids, survey_ids)


# ── 3. 删除学生轨迹清理与批量清理 ─────────────────────────────────────

def test_delete_student_cleans_account_trails_and_receipts(app):
    with app.app_context():
        cls = Class(name=f'__cmp_del_cls_{uuid.uuid4().hex[:6]}')
        stu = Student(name='轨迹学生', student_number=f'__cmp_del_{uuid.uuid4().hex[:6]}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, stu])
        db.session.flush()
        stu.class_id = cls.id
        sid = f'cmp{uuid.uuid4().hex[:20]}'
        db.session.add(AccountSession(
            id=sid, account_type='student', account_id=stu.id,
            account_name=stu.name))
        db.session.flush()
        db.session.add(AccountPageView(
            session_id=sid, account_type='student', account_id=stu.id,
            endpoint='student_home.student_home', path='/student/home'))
        db.session.commit()
        student_id, cls_id = stu.id, cls.id
    try:
        with app.app_context():
            from app.blueprints.class_management import _cleanup_student_records
            _cleanup_student_records(student_id)
            Student.query.filter_by(id=student_id).delete(
                synchronize_session=False)
            db.session.commit()
            assert AccountSession.query.filter_by(id=sid).first() is None
            assert AccountPageView.query.filter_by(session_id=sid).count() == 0
    finally:
        with app.app_context():
            AccountPageView.query.filter_by(account_id=student_id).delete(
                synchronize_session=False)
            AccountSession.query.filter_by(account_id=student_id).delete(
                synchronize_session=False)
            Student.query.filter_by(id=student_id).delete(
                synchronize_session=False)
            Class.query.filter_by(id=cls_id).delete(synchronize_session=False)
            db.session.commit()


def test_account_trail_purge_class_and_orphans(app):
    sfx = uuid.uuid4().hex[:6]
    with app.app_context():
        cls = Class(name=f'__cmp_purge_{sfx}')
        stu = Student(name='毕业学生', student_number=f'__cmp_pg_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, stu])
        db.session.flush()
        stu.class_id = cls.id
        sid = f'pg{uuid.uuid4().hex[:20]}'
        db.session.add(AccountSession(
            id=sid, account_type='student', account_id=stu.id,
            account_name=stu.name))
        db.session.flush()
        db.session.add(AccountPageView(
            session_id=sid, account_type='student', account_id=stu.id,
            endpoint='resources.study', path='/study'))
        orphan_id = f'op{uuid.uuid4().hex[:20]}'
        db.session.add(AccountSession(
            id=orphan_id, account_type='student', account_id=987654321,
            account_name='已删除学生'))
        db.session.flush()
        db.session.add(AccountPageView(
            session_id=orphan_id, account_type='student',
            account_id=987654321, endpoint='resources.study', path='/study'))
        db.session.commit()
        cls_id, stu_id = cls.id, stu.id
    admin = _client(app, is_admin=True, admin_name='管理员')
    try:
        resp = _post(admin, '/admin/account-trail/purge-class',
                     {'class_id': cls_id})
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert AccountSession.query.filter_by(id=sid).first() is None
            assert AccountPageView.query.filter_by(session_id=sid).count() == 0
            assert AccountSession.query.filter_by(id=orphan_id).first() is not None
        resp = _post(admin, '/admin/account-trail/purge-orphans')
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert AccountSession.query.filter_by(id=orphan_id).first() is None
            assert AccountPageView.query.filter_by(session_id=orphan_id).count() == 0
    finally:
        with app.app_context():
            for oid in (sid, orphan_id):
                AccountPageView.query.filter_by(session_id=oid).delete(
                    synchronize_session=False)
                AccountSession.query.filter_by(id=oid).delete(
                    synchronize_session=False)
            Student.query.filter_by(id=stu_id).delete(synchronize_session=False)
            Class.query.filter_by(id=cls_id).delete(synchronize_session=False)
            db.session.commit()


# ── 4. 优秀作品脱敏与班级范围 ─────────────────────────────────────────

def test_public_work_masks_name_and_excellent_list_scoped_by_class(app):
    sfx = uuid.uuid4().hex[:6]
    ids = {}
    try:
        with app.app_context():
            cls_a = Class(name=f'__cmp_a_{sfx}')
            cls_b = Class(name=f'__cmp_b_{sfx}')
            t_a = Teacher(username=f'__cmp_ta_{sfx}', display_name='甲老师')
            t_a.set_password('pass123456')
            stu_a = Student(name='张三丰', student_number=f'__cmp_sa_{sfx}',
                            student_class=cls_a.name, has_changed_password=True)
            stu_b = Student(name='李四光', student_number=f'__cmp_sb_{sfx}',
                            student_class=cls_b.name, has_changed_password=True)
            for s in (stu_a, stu_b):
                s.set_password('pass123456')
            db.session.add_all([cls_a, cls_b, t_a, stu_a, stu_b])
            db.session.flush()
            stu_a.class_id, stu_b.class_id = cls_a.id, cls_b.id
            t_a.classes.append(cls_a)
            res = Resource(title=f'__cmp_work_res_{sfx}', url='',
                           show_in_student=True, show_in_classroom=True,
                           creator_type='teacher', creator_teacher_id=t_a.id,
                           creator_name=t_a.display_name)
            db.session.add(res)
            db.session.flush()
            act_a = LearningActivity(resource_id=res.id,
                                     title=f'甲班活动_{sfx}', is_active=True)
            act_b = LearningActivity(resource_id=res.id,
                                     title=f'乙班活动_{sfx}', is_active=True)
            db.session.add_all([act_a, act_b])
            db.session.flush()
            work_a = StudentWork(activity_id=act_a.id, student_id=stu_a.id,
                                 title='甲班作品', text_content='内容A',
                                 status='submitted', is_excellent=True)
            work_b = StudentWork(activity_id=act_b.id, student_id=stu_b.id,
                                 title='乙班作品', text_content='内容B',
                                 status='submitted', is_excellent=True)
            db.session.add_all([work_a, work_b])
            db.session.commit()
            ids.update(t_a=t_a.id, stu_a=stu_a.id, stu_b=stu_b.id,
                       cls_a=cls_a.id, cls_b=cls_b.id, res=res.id,
                       act_a=act_a.id, act_b=act_b.id, work_a=work_a.id,
                       work_b=work_b.id, token_a=work_a.public_token)
        anon = app.test_client()
        page = anon.get(f'/works/public/{ids["token_a"]}')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '张三丰' not in html and '张**' in html

        teacher = _client(app, is_teacher=True, teacher_id=ids['t_a'],
                          teacher_name='甲老师', teacher_mode='edit')
        html = teacher.get('/works/excellent').get_data(as_text=True)
        assert f'甲班活动_{sfx}' in html and f'乙班活动_{sfx}' not in html
        assert '张三丰' not in html and '李四光' not in html

        student_a = _client(app, student_id=ids['stu_a'], student_name='张三丰')
        html = student_a.get('/works/excellent').get_data(as_text=True)
        assert f'甲班活动_{sfx}' in html and f'乙班活动_{sfx}' not in html

        admin = _client(app, is_admin=True, admin_name='管理员')
        html = admin.get('/works/excellent').get_data(as_text=True)
        assert f'甲班活动_{sfx}' in html and f'乙班活动_{sfx}' in html
        assert '张三丰' not in html and '李四光' not in html
    finally:
        with app.app_context():
            from app.models import Class as _Class
            if ids.get('work_a') or ids.get('work_b'):
                StudentWork.query.filter(StudentWork.id.in_(
                    [x for x in (ids.get('work_a'), ids.get('work_b')) if x])
                ).delete(synchronize_session=False)
            if ids.get('act_a') or ids.get('act_b'):
                LearningActivity.query.filter(LearningActivity.id.in_(
                    [x for x in (ids.get('act_a'), ids.get('act_b')) if x])
                ).delete(synchronize_session=False)
            if ids.get('res'):
                Resource.query.filter_by(id=ids['res']).delete(
                    synchronize_session=False)
            if ids.get('t_a'):
                db.session.execute(teacher_class.delete().where(
                    teacher_class.c.teacher_id == ids['t_a']))
                Teacher.query.filter_by(id=ids['t_a']).delete(
                    synchronize_session=False)
            for key in ('stu_a', 'stu_b'):
                if ids.get(key):
                    Student.query.filter_by(id=ids[key]).delete(
                        synchronize_session=False)
            for key in ('cls_a', 'cls_b'):
                if ids.get(key):
                    _Class.query.filter_by(id=ids[key]).delete(
                        synchronize_session=False)
            db.session.commit()


# ── 5. GPL 许可标注 ───────────────────────────────────────────────────

def test_gpl_license_files_pages_and_footer(app):
    license_text = (ROOT / 'LICENSE').read_text(encoding='utf-8')
    assert 'GNU GENERAL PUBLIC LICENSE' in license_text
    assert 'Version 3, 29 June 2007' in license_text
    notices = (ROOT / 'THIRD_PARTY_NOTICES.md').read_text(encoding='utf-8')
    assert 'GNU General Public License v3.0' in notices and 'PPTist' in notices
    terms = (ROOT / 'docs' / '用户协议.md').read_text(encoding='utf-8')
    assert 'GNU GPL v3.0' in terms
    third = (ROOT / 'docs' / '第三方组件与许可说明.md').read_text(encoding='utf-8')
    assert 'GPL-3.0-only' in third
    readme = (ROOT / 'README.md').read_text(encoding='utf-8')
    assert 'GNU GPL v3.0' in readme
    spa = (ROOT / 'frontend' / 'index.html').read_text(encoding='utf-8')
    assert 'V6.3.1' in spa and 'GNU GPL v3.0' in spa and 'href="/license"' in spa

    client = app.test_client()
    resp = client.get('/license')
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert 'GNU GENERAL PUBLIC LICENSE' in html
    home = client.get('/').get_data(as_text=True)
    assert '开源许可（GPL-3.0）' in home and 'href="/license"' in home
    assert 'GPL-3.0-only' in home

    # 初识系列插件不做 GPL 标注：插件注入声明保持原有版权文案
    intro_src = (ROOT / 'app' / 'services' / 'intro_plugins.py').read_text(encoding='utf-8')
    assert '商业用途请联系权利人 YINJUN' in intro_src
    assert 'GNU GPL' not in intro_src
    # 内置 Python 课程页面注入 GPL 标注
    builtin_src = (ROOT / 'app' / 'blueprints' / 'builtin_it.py').read_text(encoding='utf-8')
    assert 'GNU GPL v3.0' in builtin_src

    pack_txt = (ROOT / 'pack' / 'license-v6.0.txt').read_bytes()
    assert pack_txt.startswith(b'\xef\xbb\xbf')
    assert 'GNU GPL v3.0' in pack_txt.decode('utf-8-sig')
    rtf = (ROOT / 'pack' / 'license-v6.0.rtf').read_text(encoding='ascii')
    assert rtf.startswith('{\\rtf1') and 'GPL v3.0' in rtf
