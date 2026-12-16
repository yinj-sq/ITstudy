# -*- coding: utf-8 -*-
"""考勤状态（迟到/请假/缺勤）、请假审批与手动标注回归（2026-12-16）。"""
from datetime import date, datetime, timedelta
import uuid

import pytest

from app import create_app
from app.extensions import db
from app.models import (AttendanceLeave, AttendanceRecord, Class, Notification,
                        Student, SystemConfig)

CSRF = 'att-csrf'


@pytest.fixture(scope='module')
def app():
    return create_app()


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


def test_leave_apply_review_and_manual_mark(app):
    sfx = uuid.uuid4().hex[:8]
    with app.app_context():
        cls = Class(name=f'__att_cls_{sfx}')
        stu = Student(name=f'考勤学生_{sfx}',
                      student_number=f'__att_s_{sfx}',
                      student_class=cls.name, has_changed_password=True)
        stu.set_password('pass123456')
        db.session.add_all([cls, stu])
        db.session.flush()
        stu.class_id = cls.id
        db.session.commit()
        ids = {'cls': cls.id, 'stu': stu.id}
    student = _client(app, student_id=ids['stu'],
                      student_name=f'考勤学生_{sfx}')
    admin = _client(app, is_admin=True, admin_name='考勤管理员')
    today = date.today()
    leave_day = today + timedelta(days=1)
    leave_day2 = today + timedelta(days=2)
    old_window = None
    try:
        with app.app_context():
            old_window = SystemConfig.get('attendance_time_window')
        # 学生提交请假申请
        resp = _post(student, '/student/leave', {
            'leave_date': leave_day.isoformat(), 'leave_type': 'sick',
            'reason': '感冒发烧需要休息'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            leave = AttendanceLeave.query.filter_by(
                student_id=ids['stu'], leave_date=leave_day).one()
            assert leave.status == 'pending'
            assert leave.leave_type == 'sick'
            lid = leave.id
        # 重复提交同一日期被拦截
        _post(student, '/student/leave', {
            'leave_date': leave_day.isoformat(), 'leave_type': 'personal',
            'reason': '重复申请'})
        with app.app_context():
            assert AttendanceLeave.query.filter_by(
                student_id=ids['stu'], leave_date=leave_day).count() == 1

        # 管理员审批页可见并批准
        page = admin.get('/admin/attendance/leaves')
        assert page.status_code == 200
        html = page.get_data(as_text=True)
        assert f'考勤学生_{sfx}' in html and '感冒发烧需要休息' in html
        resp = _post(admin, f'/admin/attendance/leaves/{lid}/review', {
            'action': 'approve', 'review_note': '同意，注意休息'})
        assert resp.status_code in (302, 303)
        with app.app_context():
            leave = db.session.get(AttendanceLeave, lid)
            assert leave.status == 'approved'
            assert leave.reviewed_by == '考勤管理员'
            assert leave.review_note == '同意，注意休息'
            rec = AttendanceRecord.query.filter_by(
                record_date=leave_day, class_id=ids['cls'],
                student_id=ids['stu']).one()
            assert rec.status == 'leave' and rec.is_manual is True
            assert '请假审批通过' in (rec.mark_note or '')
            notif = Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='leave').order_by(Notification.id.desc()).first()
            assert notif is not None and notif.title == '请假申请已通过'
            assert '同意，注意休息' in (notif.body or '')
            assert notif.link == '/student/leave'
        # 学生端请假页可见审批结果
        html = student.get('/student/leave').get_data(as_text=True)
        assert '感冒发烧需要休息' in html and '同意，注意休息' in html

        # 第二条请假被驳回，不写入考勤为请假
        _post(student, '/student/leave', {
            'leave_date': leave_day2.isoformat(), 'leave_type': 'personal',
            'reason': '家中有事'})
        with app.app_context():
            lid2 = AttendanceLeave.query.filter_by(
                student_id=ids['stu'], leave_date=leave_day2).one().id
        _post(admin, f'/admin/attendance/leaves/{lid2}/review', {
            'action': 'reject', 'review_note': '请提供家长证明'})
        with app.app_context():
            assert db.session.get(AttendanceLeave, lid2).status == 'rejected'
            assert AttendanceRecord.query.filter_by(
                record_date=leave_day2, student_id=ids['stu'],
                status='leave').first() is None
            assert Notification.query.filter_by(
                user_type='student', user_id=ids['stu'],
                kind='leave').count() == 2

        # 管理员手动标注今天为「迟到」
        resp = _post(admin, '/admin/attendance/mark', {
            'date': today.isoformat(), 'class_id': str(ids['cls']),
            'student_id': str(ids['stu']), 'status': 'late',
            'note': '迟到5分钟'}, **{'X-Requested-With': 'XMLHttpRequest'})
        assert resp.status_code == 200 and resp.json['success'] is True
        with app.app_context():
            rec = AttendanceRecord.query.filter_by(
                record_date=today, class_id=ids['cls'],
                student_id=ids['stu']).one()
            assert rec.status == 'late' and rec.is_manual is True
            assert rec.mark_note == '迟到5分钟'
            assert rec.marked_by == '考勤管理员'

        # 历史接口返回全部状态计数与人工标注信息
        hist = admin.get('/admin/attendance/history', query_string={
            'date': today.isoformat(), 'class_id': ids['cls']})
        assert hist.status_code == 200
        data = hist.json['data']
        assert data['stats']['late'] == 1
        row = next(r for r in data['records'] if r['student_id'] == ids['stu'])
        assert row['status'] == 'late' and row['status_label'] == '迟到'
        assert row['is_manual'] is True and row['mark_note'] == '迟到5分钟'

        # 实时接口状态跟随人工标注
        live = admin.get('/api/attendance/status',
                         query_string={'class_id': ids['cls']})
        assert live.status_code == 200
        srow = next(s for s in live.json['data']['students']
                    if s['id'] == ids['stu'])
        assert srow['status'] == 'late' and srow['is_manual'] is True
        assert srow['mark_note'] == '迟到5分钟'

        # 学生随后登录/心跳不覆盖人工标注状态
        with app.app_context():
            SystemConfig.set('attendance_time_window', '00:00-23:59')
            db.session.commit()
            SystemConfig._invalidate_cache()
            stu_row = db.session.get(Student, ids['stu'])
            stu_row.login_time = datetime.now()
            stu_row.last_seen = datetime.now()
            db.session.commit()
            from app.services.attendance_service import (
                record_student_login, update_student_last_seen)
            record_student_login(stu_row)
            update_student_last_seen(stu_row)
            rec = AttendanceRecord.query.filter_by(
                record_date=today, class_id=ids['cls'],
                student_id=ids['stu']).one()
            assert rec.status == 'late' and rec.is_manual is True

        # Excel 导出可用
        exp = admin.get('/admin/attendance/export', query_string={
            'date': today.isoformat(), 'class_id': ids['cls']})
        assert exp.status_code == 200
        assert b'PK' in exp.data[:4]
    finally:
        with app.app_context():
            SystemConfig.set('attendance_time_window',
                             old_window if old_window is not None else '07:00-22:00')
            db.session.commit()
            SystemConfig._invalidate_cache()
            Notification.query.filter(
                Notification.user_type == 'student',
                Notification.user_id == ids['stu']).delete(
                    synchronize_session=False)
            Notification.query.filter(
                Notification.user_type == 'admin',
                Notification.kind == 'leave',
                Notification.title.contains(f'考勤学生_{sfx}')).delete(
                    synchronize_session=False)
            AttendanceLeave.query.filter_by(student_id=ids['stu']).delete(
                synchronize_session=False)
            AttendanceRecord.query.filter_by(student_id=ids['stu']).delete(
                synchronize_session=False)
            Student.query.filter_by(id=ids['stu']).delete(
                synchronize_session=False)
            Class.query.filter_by(id=ids['cls']).delete(
                synchronize_session=False)
            db.session.commit()
