# -*- coding: utf-8 -*-
"""申诉回复、通知扩展（问卷/公告）、通知清理策略回归（2026-12-16）。"""
from datetime import datetime, timedelta
import uuid

import pytest

from app import create_app
from app.extensions import cache, db
from app.models import (Appeal, Class, ClassroomSession, Log, Notification,
                        Resource, Student, Survey, SurveyAnswer, SurveyQuestion,
                        Teacher, TeachingSession, teacher_class)

CSRF = 'appeal-notif-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


def _client(app, **sess):
    c = app.test_client()
    with c.session_transaction() as s:
        s.update(sess)
        s['csrf_token'] = CSRF
    return c


def _post(client, path, data=None):
    body = dict(data or {})
    body.setdefault('csrf_token', CSRF)
    return client.post(path, data=body, headers={'X-CSRFToken': CSRF})


def test_appeal_reply_visible_to_student_and_notified(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__ap_cls_{sfx}')
        cls2 = Class(name=f'__ap_cls2_{sfx}')
        t_in = Teacher(username=f'__ap_t1_{sfx}', display_name='本班教师')
        t_out = Teacher(username=f'__ap_t2_{sfx}', display_name='外班教师')
        for t in (t_in, t_out):
            t.set_password('pass123456')
        stu = Student(name='申诉学生', student_number=f'__ap_s_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, cls2, t_in, t_out, stu])
        db.session.flush()
        stu.class_id, t_in.classes = cls.id, [cls]
        t_out.classes = [cls2]
        a1 = Appeal(student_id=stu.id, message='第一次申诉')
        a2 = Appeal(student_id=stu.id, message='第二次申诉')
        db.session.add_all([a1, a2])
        db.session.commit()
        ids = {'cls': cls.id, 'cls2': cls2.id, 'stu': stu.id,
               't_in': t_in.id, 't_out': t_out.id,
               'a1': a1.id, 'a2': a2.id}
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        resp = _post(admin, f'/admin/appeal/reply/{ids["a1"]}',
                     {'reply': '已核实并处理，请查收'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            a1 = db.session.get(Appeal, ids['a1'])
            assert a1.reply == '已核实并处理，请查收'
            assert a1.replied_by == '管理员'
            assert a1.replied_at is not None and a1.is_read is True
            notif = Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='appeal').first()
            assert notif is not None
            assert notif.title == '你的申诉已收到回复'
            assert '已核实并处理' in (notif.body or '')
            assert notif.link == '/groups'

        # 外班教师不可回复；本班教师可回复并发通知
        t_out = _client(app, is_teacher=True, teacher_id=ids['t_out'],
                        teacher_name='外班教师', teacher_mode='edit')
        resp = _post(t_out, f'/admin/appeal/reply/{ids["a2"]}',
                     {'reply': '越权回复'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert db.session.get(Appeal, ids['a2']).reply is None
        t_in = _client(app, is_teacher=True, teacher_id=ids['t_in'],
                       teacher_name='本班教师', teacher_mode='edit')
        resp = _post(t_in, f'/admin/appeal/reply/{ids["a2"]}',
                     {'reply': '本班老师回复'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            a2 = db.session.get(Appeal, ids['a2'])
            assert a2.reply == '本班老师回复'
            assert a2.replied_by == '本班教师'
            assert Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='appeal').count() == 2

        # 学生在 /groups 页面能看到自己的申诉与回复
        student = _client(app, student_id=ids['stu'], student_name='申诉学生')
        page = student.get('/groups')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert '我的申诉记录' in html
        assert '已核实并处理，请查收' in html
        assert '本班老师回复' in html
    finally:
        with app.app_context():
            Notification.query.filter(
                Notification.user_type == 'student',
                Notification.user_id == ids['stu']).delete(
                    synchronize_session=False)
            Log.query.filter(Log.action == '回复学生申诉').delete(
                synchronize_session=False)
            Appeal.query.filter(Appeal.student_id == ids['stu']).delete(
                synchronize_session=False)
            Student.query.filter_by(id=ids['stu']).delete(
                synchronize_session=False)
            for key in ('t_in', 't_out'):
                db.session.execute(teacher_class.delete().where(
                    teacher_class.c.teacher_id == ids[key]))
                Teacher.query.filter_by(id=ids[key]).delete(
                    synchronize_session=False)
            Class.query.filter(Class.id.in_([ids['cls'], ids['cls2']])).delete(
                synchronize_session=False)
            db.session.commit()


def test_survey_publish_notifies_accessible_students(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__sn_cls_{sfx}')
        teacher = Teacher(username=f'__sn_t_{sfx}', display_name='问卷教师')
        teacher.set_password('pass123456')
        stu = Student(name='问卷学生', student_number=f'__sn_s_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, teacher, stu])
        db.session.flush()
        stu.class_id = cls.id
        teacher.classes.append(cls)
        res = Resource(title=f'__sn_res_{sfx}', url='',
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
        ids = {'cls': cls.id, 'teacher': teacher.id, 'stu': stu.id,
               'res': res.id}
    survey_id = None
    try:
        teacher_client = _client(app, is_teacher=True,
                                 teacher_id=ids['teacher'],
                                 teacher_name='问卷教师',
                                 teacher_mode='edit')
        form = {
            'title': f'反馈问卷_{sfx}', 'description': '请填写',
            'q_type': ['text'], 'q_title': ['意见'], 'q_options': [''],
            'q_rows': [''],
        }
        resp = _post(teacher_client,
                     f'/teacher/resources/{ids["res"]}/surveys/new', form)
        assert resp.status_code in (302, 303)
        with app.app_context():
            survey = Survey.query.filter_by(resource_id=ids['res']).one()
            survey_id = survey.id
            assert Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='survey').count() == 0
        # 发布（toggle）→ 通知可访问学生
        resp = _post(teacher_client, f'/teacher/surveys/{survey_id}/toggle')
        assert resp.status_code in (302, 303)
        with app.app_context():
            rows = Notification.query.filter_by(
                user_type='student', user_id=ids['stu'], kind='survey').all()
            assert len(rows) == 1
            assert rows[0].title == f'新问卷：反馈问卷_{sfx}'
            assert rows[0].link == f'/study/survey/{survey_id}'
        # 关闭不通知；再次发布再通知一次
        _post(teacher_client, f'/teacher/surveys/{survey_id}/toggle')
        with app.app_context():
            assert Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='survey').count() == 1
        _post(teacher_client, f'/teacher/surveys/{survey_id}/toggle')
        with app.app_context():
            assert Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='survey').count() == 2
    finally:
        with app.app_context():
            if survey_id:
                Notification.query.filter(
                    Notification.user_type == 'student',
                    Notification.user_id == ids['stu'],
                    Notification.kind == 'survey').delete(
                        synchronize_session=False)
                from app.models import SurveyReceipt
                SurveyReceipt.query.filter_by(survey_id=survey_id).delete(
                    synchronize_session=False)
                SurveyAnswer.query.filter_by(survey_id=survey_id).delete(
                    synchronize_session=False)
                SurveyQuestion.query.filter_by(survey_id=survey_id).delete(
                    synchronize_session=False)
                Survey.query.filter_by(id=survey_id).delete(
                    synchronize_session=False)
            TeachingSession.query.filter_by(resource_id=ids['res']).delete(
                synchronize_session=False)
            Resource.query.filter_by(id=ids['res']).delete(
                synchronize_session=False)
            db.session.execute(teacher_class.delete().where(
                teacher_class.c.teacher_id == ids['teacher']))
            Teacher.query.filter_by(id=ids['teacher']).delete(
                synchronize_session=False)
            Student.query.filter_by(id=ids['stu']).delete(
                synchronize_session=False)
            ClassroomSession.query.filter_by(class_id=ids['cls']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
            db.session.commit()


def test_admin_announcements_and_notification_cleanup(app):
    sfx = uuid.uuid4().hex[:8]
    title = f'系统公告_{sfx}'
    with app.app_context():
        cls = Class(name=f'__an_cls_{sfx}')
        stu1 = Student(name='公告学生1', student_number=f'__an_s1_{sfx}',
                       student_class=cls.name, has_changed_password=True)
        stu2 = Student(name='公告学生2', student_number=f'__an_s2_{sfx}',
                       student_class=cls.name, has_changed_password=True)
        teacher = Teacher(username=f'__an_t_{sfx}', display_name='公告教师')
        for u in (stu1, stu2, teacher):
            u.set_password('pass123456')
        db.session.add_all([cls, stu1, stu2, teacher])
        db.session.flush()
        stu1.class_id, stu2.class_id = cls.id, cls.id
        db.session.commit()
        ids = {'cls': cls.id, 'stu1': stu1.id, 'stu2': stu2.id,
               'teacher': teacher.id}
    try:
        admin = _client(app, is_admin=True, admin_name='管理员')
        resp = _post(admin, '/admin/announcements', {
            'title': title, 'body': '明天上午停课检修',
            'audience': 'class', 'class_id': str(ids['cls'])})
        assert resp.status_code in (302, 303)
        with app.app_context():
            rows = Notification.query.filter_by(
                kind='system', title=title).all()
            assert {r.user_type for r in rows} == {'student'}
            assert {r.user_id for r in rows} == {ids['stu1'], ids['stu2']}
            log = Log.query.filter_by(action='发布系统公告').order_by(
                Log.id.desc()).first()
            assert log is not None and title in (log.detail or '')
        resp = _post(admin, '/admin/announcements', {
            'title': title, 'body': '教师会议通知',
            'audience': 'teachers'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            assert Notification.query.filter_by(
                user_type='teacher', user_id=ids['teacher'],
                kind='system', title=title).count() == 1
        page = admin.get('/admin/announcements')
        assert page.status_code == 200
        assert title in page.get_data(as_text=True)

        # 通知清理策略：已读 180 天 / 未读 365 天
        now = datetime.now()
        with app.app_context():
            db.session.add_all([
                Notification(user_type='student', user_id=ids['stu1'],
                             kind='system', title='旧已读',
                             is_read=True,
                             created_at=now - timedelta(days=200)),
                Notification(user_type='student', user_id=ids['stu1'],
                             kind='system', title='旧未读',
                             is_read=False,
                             created_at=now - timedelta(days=400)),
                Notification(user_type='student', user_id=ids['stu1'],
                             kind='system', title='180天未读保留',
                             is_read=False,
                             created_at=now - timedelta(days=200)),
            ])
            db.session.commit()
            cache.delete('notifications:cleanup:last')
            from app.services.notifications import cleanup_old_notifications
            deleted = cleanup_old_notifications(read_days=180, unread_days=365)
            assert deleted >= 2
            titles = {n.title for n in Notification.query.filter_by(
                user_id=ids['stu1']).all()}
            assert '旧已读' not in titles and '旧未读' not in titles
            assert '180天未读保留' in titles
    finally:
        with app.app_context():
            Notification.query.filter(
                Notification.user_id.in_(
                    [ids['stu1'], ids['stu2'], ids['teacher']])).delete(
                        synchronize_session=False)
            Notification.query.filter_by(title=title).delete(
                synchronize_session=False)
            Log.query.filter(Log.action == '发布系统公告').filter(
                Log.detail.contains(title)).delete(synchronize_session=False)
            Student.query.filter(Student.id.in_(
                [ids['stu1'], ids['stu2']])).delete(synchronize_session=False)
            Teacher.query.filter_by(id=ids['teacher']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
            db.session.commit()
            cache.delete('notifications:cleanup:last')
