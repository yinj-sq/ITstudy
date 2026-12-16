# -*- coding: utf-8 -*-
"""站内通知服务（2026-12-16）。

add_notification / notify_many 只向当前 session 添加 Notification，
事务由调用方随业务一起 commit（避免通知写入脱离业务事务单独提交）。
"""
from datetime import datetime, timedelta

from app.extensions import cache, db
from app.models import Notification

# 单次群发上限：防全年级/超大班一次写入过多通知行（大型学校整年级 >500 人）
_MAX_FANOUT = 5000
_CLEANUP_THROTTLE_KEY = 'notifications:cleanup:last'


def add_notification(user_type, user_id, kind, title, body='', link=''):
    """向单个用户添加一条通知（不提交事务）。返回通知对象或 None。"""
    if not user_id or not title:
        return None
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None
    notif = Notification(
        user_type=str(user_type or 'student')[:20],
        user_id=uid,
        kind=str(kind or 'system')[:30],
        title=str(title)[:200],
        body=str(body or '')[:2000],
        link=str(link or '')[:300],
    )
    db.session.add(notif)
    return notif


def notify_many(user_type, user_ids, kind, title, body='', link='',
                limit=None):
    """向一批用户写通知（不提交事务），默认最多 _MAX_FANOUT 条。

    limit 传入时按该上限限制（如系统公告按实际人数发送）。
    """
    cap = _MAX_FANOUT if limit is None else max(0, int(limit))
    count = 0
    seen = set()
    for uid in user_ids or []:
        if count >= cap:
            break
        try:
            uid_int = int(uid)
        except (TypeError, ValueError):
            continue
        if uid_int in seen:
            continue
        seen.add(uid_int)
        if add_notification(user_type, uid_int, kind, title, body, link):
            count += 1
    return count


def cleanup_old_notifications(read_days=180, unread_days=365):
    """按保留策略清理过期通知（按天节流，失败不影响页面）。

    已读通知保留 read_days 天，未读通知保留 unread_days 天；默认 180/365 天。
    返回本次删除行数。
    """
    try:
        if cache.get(_CLEANUP_THROTTLE_KEY):
            return 0
        cache.set(_CLEANUP_THROTTLE_KEY, 1, timeout=24 * 3600)
        now = datetime.now()
        read_cutoff = now - timedelta(days=max(1, int(read_days)))
        unread_cutoff = now - timedelta(days=max(1, int(unread_days)))
        deleted = Notification.query.filter(
            Notification.is_read.is_(True),
            Notification.created_at < read_cutoff).delete(
                synchronize_session=False)
        deleted += Notification.query.filter(
            Notification.is_read.is_(False),
            Notification.created_at < unread_cutoff).delete(
                synchronize_session=False)
        if deleted:
            db.session.commit()
        return deleted
    except Exception:
        db.session.rollback()
        return 0
