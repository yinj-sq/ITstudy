# -*- coding: utf-8 -*-
"""站内通知中心：学生/教师/管理员统一入口。

- GET  /notifications                  通知列表（分页）
- POST /notifications/read/<id>        标记单条已读（点击后跳转 link）
- POST /notifications/read-all         全部标为已读
- GET  /api/notifications/unread_count 未读数（导航栏铃铛角标）
"""
from flask import (Blueprint, jsonify, redirect, render_template, request,
                   session, url_for)

from app.decorators import authenticated_required
from app.extensions import db
from app.models import Notification
from app.utils import paginate_query

notifications_bp = Blueprint('notifications', __name__, url_prefix='')


def current_identity():
    """当前登录主体的通知归属 (user_type, user_id)。"""
    if session.get('is_admin'):
        try:
            uid = int(session.get('admin_account_id') or 0)
        except (TypeError, ValueError):
            uid = 0
        return 'admin', uid
    if session.get('is_teacher') and session.get('teacher_id'):
        try:
            return 'teacher', int(session.get('teacher_id'))
        except (TypeError, ValueError):
            pass
    if session.get('student_id'):
        try:
            return 'student', int(session.get('student_id'))
        except (TypeError, ValueError):
            pass
    return None


def _wants_json():
    return (request.path.startswith('/api/')
            or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            or request.accept_mimetypes.best == 'application/json')


def _unread_for(ident):
    return Notification.query.filter_by(
        user_type=ident[0], user_id=ident[1], is_read=False).count()


@notifications_bp.route('/notifications')
@authenticated_required
def notifications_page():
    ident = current_identity()
    if not ident:
        return redirect(url_for('auth.login'))
    from app.services.notifications import cleanup_old_notifications
    cleanup_old_notifications()
    query = Notification.query.filter_by(
        user_type=ident[0], user_id=ident[1]).order_by(
            Notification.created_at.desc(), Notification.id.desc())
    pagination = paginate_query(query, default_per_page=20, max_per_page=50)
    return render_template('notifications.html',
                           notifications=pagination.items,
                           pagination=pagination,
                           unread=_unread_for(ident))


@notifications_bp.route('/notifications/read/<int:notification_id>',
                        methods=['POST'])
@authenticated_required
def mark_read(notification_id):
    ident = current_identity()
    if not ident:
        if _wants_json():
            return jsonify({'success': False, 'message': '请先登录'}), 401
        return redirect(url_for('auth.login'))
    notif = Notification.query.filter_by(
        id=notification_id, user_type=ident[0],
        user_id=ident[1]).first()
    if not notif:
        if _wants_json():
            return jsonify({'success': False, 'message': '通知不存在'}), 404
        return redirect(url_for('notifications.notifications_page'))
    if not notif.is_read:
        notif.is_read = True
        db.session.commit()
    if _wants_json():
        return jsonify({'success': True, 'unread': _unread_for(ident)})
    link = notif.link or ''
    if not (link.startswith('/') and not link.startswith('//')):
        link = url_for('notifications.notifications_page')
    return redirect(link)


@notifications_bp.route('/notifications/read-all', methods=['POST'])
@authenticated_required
def mark_all_read():
    ident = current_identity()
    if not ident:
        if _wants_json():
            return jsonify({'success': False, 'message': '请先登录'}), 401
        return redirect(url_for('auth.login'))
    Notification.query.filter_by(
        user_type=ident[0], user_id=ident[1], is_read=False).update(
            {Notification.is_read: True}, synchronize_session=False)
    db.session.commit()
    if _wants_json():
        return jsonify({'success': True, 'unread': 0})
    return redirect(url_for('notifications.notifications_page'))


@notifications_bp.route('/api/notifications/unread_count')
@authenticated_required
def unread_count():
    ident = current_identity()
    count = _unread_for(ident) if ident else 0
    return jsonify({'success': True, 'count': count})
