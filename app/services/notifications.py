# -*- coding: utf-8 -*-
"""站内通知服务（2026-12-16）。

add_notification / notify_many 只向当前 session 添加 Notification，
事务由调用方随业务一起 commit（避免通知写入脱离业务事务单独提交）。
"""
from app.extensions import db
from app.models import Notification

# 单次群发上限：防全年级/超大班一次写入过多通知行
_MAX_FANOUT = 500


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


def notify_many(user_type, user_ids, kind, title, body='', link=''):
    """向一批用户写通知（不提交事务），最多 _MAX_FANOUT 条。"""
    count = 0
    seen = set()
    for uid in user_ids or []:
        if count >= _MAX_FANOUT:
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
