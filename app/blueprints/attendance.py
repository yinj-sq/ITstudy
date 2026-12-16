"""
签到管理蓝图
功能：实时签到状态显示、按班级查看、自动刷新、未签到高亮、
      每日签到历史记录（按日期/班级筛选与导出）
"""
from datetime import date, datetime

from flask import (Blueprint, flash, jsonify, redirect, render_template,
                   request, send_file, session, url_for)
from sqlalchemy.orm import joinedload
from app.decorators import admin_login_required, login_required
from app.extensions import db
from app.utils import get_classes_cached, parse_int

attendance_bp = Blueprint('attendance', __name__, url_prefix='')


@attendance_bp.route('/admin/attendance')
@admin_login_required
def admin_attendance():
    """签到管理页面"""
    from app.models import AttendanceLeave, Schedule
    classes = get_classes_cached()
    class_id = request.args.get('class_id', '', type=str)
    pending_leaves = AttendanceLeave.query.filter_by(status='pending').count()
    period_names = [
        row[0] for row in db.session.query(Schedule.period_name).filter_by(
            is_active=True).order_by(Schedule.sort_order, Schedule.id).all()]
    if not period_names:
        period_names = [f'第{i}节' for i in range(1, 9)]
    return render_template('admin_attendance.html',
                           classes=classes,
                           class_id=class_id,
                           pending_leaves=pending_leaves,
                           period_names=period_names,
                           today=date.today().strftime('%Y-%m-%d'))


@attendance_bp.route('/admin/attendance/history')
@admin_login_required
def attendance_history():
    """每日签到历史查询（日期 + 班级筛选，懒补全离线记录）"""
    from app.services.attendance_service import get_history, STATUS_LABELS
    from app.models import Class
    date_str = request.args.get('date', '')
    class_id = request.args.get('class_id', '', type=str)
    try:
        query_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else date.today()
    except ValueError:
        return jsonify({'success': False, 'message': '日期格式无效'}), 400
    cid = parse_int(class_id)
    if not cid:
        return jsonify({'success': False, 'message': '请选择班级'}), 400
    cls = db.session.get(Class, cid)
    if not cls:
        return jsonify({'success': False, 'message': '班级不存在'}), 404
    records, stats = get_history(query_date, cid)
    data = [{
        'student_id': r.student_id,
        'student_number': '',
        'name': r.name,
        'status': r.status,
        'status_label': STATUS_LABELS.get(r.status, '未签到'),
        'is_manual': bool(r.is_manual),
        'mark_note': r.mark_note or '',
        'marked_by': r.marked_by or '',
        'login_time': r.login_time.strftime('%Y-%m-%d %H:%M:%S') if r.login_time else '',
        'last_seen': r.last_seen.strftime('%Y-%m-%d %H:%M:%S') if r.last_seen else '',
        'seat_number': r.seat_number,
    } for r in records]
    # 补充学号
    from app.models import Student
    sid_map = {s.id: s for s in Student.query.filter(
        Student.id.in_([r.student_id for r in records])).all()}
    for item, r in zip(data, records):
        stu = sid_map.get(r.student_id)
        item['student_number'] = stu.student_number if stu else ''
    return jsonify({'success': True, 'data': {
        'date': str(query_date),
        'class_name': cls.name,
        'stats': stats,
        'records': data,
    }})


@attendance_bp.route('/admin/attendance/export')
@admin_login_required
def attendance_export():
    """导出指定日期+班级的签到记录为 Excel"""
    from app.services.attendance_service import export_history
    from app.models import Class
    date_str = request.args.get('date', '')
    class_id = request.args.get('class_id', '', type=str)
    try:
        query_date = datetime.strptime(date_str, '%Y-%m-%d').date() if date_str else date.today()
    except ValueError:
        return '日期格式无效', 400
    cid = parse_int(class_id)
    if not cid:
        return '请选择班级', 400
    cls = db.session.get(Class, cid)
    if not cls:
        return '班级不存在', 404
    buf = export_history(query_date, cid, cls.name)
    return send_file(buf, as_attachment=True,
                     download_name=f'{cls.name}_签到_{query_date.strftime("%Y%m%d")}.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@attendance_bp.route('/student/leave', methods=['GET', 'POST'])
@login_required
def student_leave():
    """学生请假申请与记录查看。"""
    from app.models import (AdminAccount, AttendanceLeave, Student)
    from app.services.attendance_service import (LEAVE_STATUS_LABELS,
                                                 LEAVE_TYPE_LABELS)
    student = db.session.get(Student, session.get('student_id'))
    if not student:
        return redirect(url_for('auth.login'))
    if request.method == 'POST':
        date_str = (request.form.get('leave_date') or '').strip()
        leave_type = (request.form.get('leave_type') or 'personal').strip()
        reason = (request.form.get('reason') or '').strip()
        try:
            leave_date = datetime.strptime(date_str, '%Y-%m-%d').date()
        except ValueError:
            flash('请选择有效的请假日期', 'danger')
            return redirect(url_for('attendance.student_leave'))
        if leave_type not in LEAVE_TYPE_LABELS:
            flash('请假类型无效', 'danger')
            return redirect(url_for('attendance.student_leave'))
        if not reason:
            flash('请填写请假原因', 'danger')
            return redirect(url_for('attendance.student_leave'))
        if len(reason) > 200:
            flash('请假原因不超过 200 字', 'danger')
            return redirect(url_for('attendance.student_leave'))
        if leave_date < date.today():
            flash('不能申请过去日期的请假', 'danger')
            return redirect(url_for('attendance.student_leave'))
        if not student.class_id:
            flash('你尚未分班，无法提交请假申请', 'danger')
            return redirect(url_for('attendance.student_leave'))
        existing = AttendanceLeave.query.filter(
            AttendanceLeave.student_id == student.id,
            AttendanceLeave.leave_date == leave_date,
            AttendanceLeave.status.in_(['pending', 'approved'])).first()
        if existing:
            flash('该日期已有待审批或已通过的请假，请勿重复提交', 'warning')
            return redirect(url_for('attendance.student_leave'))
        leave = AttendanceLeave(
            student_id=student.id, class_id=student.class_id,
            leave_date=leave_date, leave_type=leave_type, reason=reason)
        db.session.add(leave)
        db.session.flush()
        try:
            from app.services.notifications import add_notification
            for acct in AdminAccount.query.filter_by(is_active=True).all():
                add_notification(
                    'admin', acct.id, 'leave', f'新的请假申请：{student.name}',
                    f'{leave_date} {LEAVE_TYPE_LABELS.get(leave_type, leave_type)}：{reason}',
                    '/admin/attendance/leaves')
        except Exception:
            db.session.rollback()
            flash('提交请假申请失败，请重试', 'danger')
            return redirect(url_for('attendance.student_leave'))
        db.session.commit()
        flash('请假申请已提交，等待管理员审批', 'success')
        return redirect(url_for('attendance.student_leave'))
    leaves = AttendanceLeave.query.filter_by(
        student_id=student.id).order_by(
        AttendanceLeave.leave_date.desc(), AttendanceLeave.id.desc()).limit(30).all()
    return render_template('student_leave.html', leaves=leaves,
                           leave_types=LEAVE_TYPE_LABELS,
                           leave_status=LEAVE_STATUS_LABELS,
                           today=date.today().isoformat())


@attendance_bp.route('/admin/attendance/leaves')
@admin_login_required
def admin_attendance_leaves():
    """请假审批列表（按状态筛选）。"""
    from sqlalchemy import func
    from app.models import AttendanceLeave
    from app.services.attendance_service import (LEAVE_STATUS_LABELS,
                                                 LEAVE_TYPE_LABELS)
    status = (request.args.get('status') or 'pending').strip()
    if status not in ('pending', 'approved', 'rejected', 'all'):
        status = 'pending'
    query = AttendanceLeave.query.options(
        joinedload(AttendanceLeave.student),
        joinedload(AttendanceLeave.class_))
    if status != 'all':
        query = query.filter_by(status=status)
    leaves = query.order_by(
        AttendanceLeave.created_at.desc(), AttendanceLeave.id.desc()).limit(200).all()
    counts = {k: 0 for k in LEAVE_STATUS_LABELS}
    for st, cnt in db.session.query(
            AttendanceLeave.status, func.count(AttendanceLeave.id)).group_by(
            AttendanceLeave.status).all():
        counts[st] = cnt
    return render_template('admin_attendance_leaves.html', leaves=leaves,
                           status=status, counts=counts,
                           leave_status=LEAVE_STATUS_LABELS,
                           leave_types=LEAVE_TYPE_LABELS)


@attendance_bp.route('/admin/attendance/leaves/<int:leave_id>/review',
                     methods=['POST'])
@admin_login_required
def review_leave(leave_id):
    """管理员审批请假：通过时写入当天考勤为请假，并通知学生。"""
    from app.models import AttendanceLeave
    from app.services.attendance_service import (LEAVE_TYPE_LABELS,
                                                 apply_approved_leave)
    from app.services.notifications import add_notification
    leave = db.get_or_404(AttendanceLeave, leave_id)
    action = (request.form.get('action') or '').strip()
    note = (request.form.get('review_note') or '').strip()[:200]
    if leave.status != 'pending':
        flash('该请假申请已处理', 'warning')
        return redirect(url_for('attendance.admin_attendance_leaves'))
    if action not in ('approve', 'reject'):
        flash('无效的审批操作', 'danger')
        return redirect(url_for('attendance.admin_attendance_leaves'))
    reviewer = session.get('admin_name') or '管理员'
    now = datetime.now()
    leave.reviewed_by = reviewer
    leave.reviewed_at = now
    leave.review_note = note or None
    type_label = LEAVE_TYPE_LABELS.get(leave.leave_type, leave.leave_type or '请假')
    if action == 'approve':
        leave.status = 'approved'
        try:
            apply_approved_leave(leave, reviewer=reviewer)
        except ValueError as exc:
            db.session.rollback()
            flash(f'审批失败：{exc}（学生可能已转班或删除）', 'danger')
            return redirect(url_for('attendance.admin_attendance_leaves'))
        title = '请假申请已通过'
        body = f'{leave.leave_date} 的{type_label}申请已通过。'
    else:
        leave.status = 'rejected'
        title = '请假申请未通过'
        body = f'{leave.leave_date} 的{type_label}申请未通过。'
    if note:
        body += f' 审批备注：{note}'
    add_notification('student', leave.student_id, 'leave', title, body,
                     '/student/leave')
    db.session.commit()
    if action == 'approve':
        from app.extensions import cache
        cache.delete('attendance:status:all')
        cache.delete(f'attendance:status:{leave.class_id}')
        flash('已通过请假申请，并标记当天考勤为请假', 'success')
    else:
        flash('已驳回请假申请', 'success')
    return redirect(url_for('attendance.admin_attendance_leaves'))


@attendance_bp.route('/admin/attendance/mark', methods=['POST'])
@admin_login_required
def admin_attendance_mark():
    """管理员手动标注某学生某天的考勤状态（迟到/请假/缺勤/已签到/未签到）。"""
    from app.services.attendance_service import STATUS_LABELS, mark_attendance
    wants_json = (request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                  or request.accept_mimetypes.best == 'application/json')
    date_str = (request.form.get('date') or '').strip()
    try:
        record_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        if wants_json:
            return jsonify({'success': False, 'message': '日期格式无效'}), 400
        flash('日期格式无效', 'danger')
        return redirect(url_for('attendance.admin_attendance'))
    class_id = parse_int(request.form.get('class_id'))
    student_id = parse_int(request.form.get('student_id'))
    status = (request.form.get('status') or '').strip()
    note = (request.form.get('note') or '').strip()[:200]
    if not class_id or not student_id or status not in STATUS_LABELS:
        if wants_json:
            return jsonify({'success': False, 'message': '参数无效'}), 400
        flash('参数无效', 'danger')
        return redirect(url_for('attendance.admin_attendance'))
    try:
        mark_attendance(record_date, class_id, student_id, status, note=note,
                        marked_by=session.get('admin_name') or '管理员')
    except ValueError as exc:
        if wants_json:
            return jsonify({'success': False, 'message': str(exc)}), 400
        flash(str(exc), 'danger')
        return redirect(url_for('attendance.admin_attendance',
                                class_id=class_id, date=date_str, tab='history'))
    from app.extensions import cache
    cache.delete('attendance:status:all')
    cache.delete(f'attendance:status:{class_id}')
    if wants_json:
        return jsonify({'success': True, 'message': '考勤状态已更新'})
    flash('考勤状态已更新', 'success')
    return redirect(url_for('attendance.admin_attendance',
                            class_id=class_id, date=date_str, tab='history'))


@attendance_bp.route('/admin/attendance/period-data')
@admin_login_required
def attendance_period_data():
    """按节次考勤标注数据：名单、状态与节次统计汇总。"""
    from app.services.attendance_service import (period_marks_overview,
                                                 period_summary)
    from app.models import Class
    date_str = request.args.get('date', '')
    class_id = parse_int(request.args.get('class_id'))
    period_name = (request.args.get('period') or '').strip()
    try:
        query_date = datetime.strptime(date_str, '%Y-%m-%d').date() \
            if date_str else date.today()
    except ValueError:
        return jsonify({'success': False, 'message': '日期格式无效'}), 400
    if not class_id or not db.session.get(Class, class_id):
        return jsonify({'success': False, 'message': '请选择班级'}), 400
    if not period_name:
        return jsonify({'success': False, 'message': '请选择节次'}), 400
    rows, stats = period_marks_overview(query_date, class_id, period_name)
    summaries = period_summary(query_date, class_id)
    return jsonify({'success': True, 'data': {
        'date': query_date.isoformat(), 'period': period_name,
        'stats': stats, 'rows': rows, 'summaries': summaries,
    }})


@attendance_bp.route('/admin/attendance/period-mark', methods=['POST'])
@admin_login_required
def attendance_period_mark():
    """按节次手动标注考勤状态。"""
    from app.services.attendance_service import (STATUS_LABELS,
                                                 mark_period_attendance)
    wants_json = (request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                  or request.accept_mimetypes.best == 'application/json')
    date_str = (request.form.get('date') or '').strip()
    period_name = (request.form.get('period') or '').strip()
    try:
        record_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        if wants_json:
            return jsonify({'success': False, 'message': '日期格式无效'}), 400
        flash('日期格式无效', 'danger')
        return redirect(url_for('attendance.admin_attendance'))
    class_id = parse_int(request.form.get('class_id'))
    student_id = parse_int(request.form.get('student_id'))
    status = (request.form.get('status') or '').strip()
    note = (request.form.get('note') or '').strip()[:200]
    if not class_id or not student_id or status not in STATUS_LABELS \
            or not period_name:
        if wants_json:
            return jsonify({'success': False, 'message': '参数无效'}), 400
        flash('参数无效', 'danger')
        return redirect(url_for('attendance.admin_attendance'))
    try:
        mark_period_attendance(
            record_date, class_id, student_id, period_name, status,
            note=note, marked_by=session.get('admin_name') or '管理员')
    except ValueError as exc:
        if wants_json:
            return jsonify({'success': False, 'message': str(exc)}), 400
        flash(str(exc), 'danger')
        return redirect(url_for('attendance.admin_attendance',
                                class_id=class_id, date=date_str,
                                period=period_name, tab='period'))
    if wants_json:
        return jsonify({'success': True, 'message': '节次考勤已更新'})
    flash('节次考勤已更新', 'success')
    return redirect(url_for('attendance.admin_attendance',
                            class_id=class_id, date=date_str,
                            period=period_name, tab='period'))
