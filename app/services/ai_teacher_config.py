# -*- coding: utf-8 -*-
"""教师 AI 配置与学生共享配置选择辅助（自 app.blueprints.ai 拆分）。"""
from datetime import datetime

from app.extensions import db
from app.services.ai_presets import _is_safe_outbound_url


def _teacher_ai_config(teacher_id):
    from app.models import TeacherAIConfig
    if not teacher_id:
        return None
    return TeacherAIConfig.query.filter_by(teacher_id=teacher_id).first()


def _teacher_transient_key(teacher_id):
    return f'teacher_ai_transient:{teacher_id}'


def _get_teacher_transient_config(teacher_id):
    from app.extensions import cache
    data = cache.get(_teacher_transient_key(teacher_id))
    if not isinstance(data, dict):
        return None
    raw_key = data.get('api_key')
    if not (raw_key and data.get('api_url') and data.get('model')):
        return None
    # 缓存值中的 api_key 落盘前已加密（cache_type=filesystem 会写磁盘）；
    # decrypt_secret 对旧版明文缓存值原样返回，兼容升级前已写入的条目
    try:
        from app.credential_crypto import decrypt_secret
        api_key = decrypt_secret(raw_key)
    except ValueError:
        return None
    if not api_key:
        return None
    data = dict(data)
    data['api_key'] = api_key
    return data


def _set_teacher_transient_config(teacher_id, data):
    from app.extensions import cache
    from app.credential_crypto import encrypt_secret
    stored = dict(data)
    stored['api_key'] = encrypt_secret(stored.get('api_key'))
    cache.set(_teacher_transient_key(teacher_id), stored, timeout=12 * 3600)


def _clear_teacher_transient_config(teacher_id):
    from app.extensions import cache
    cache.delete(_teacher_transient_key(teacher_id))


def _teacher_share_class_ids(teacher_id):
    from app.models import TeacherAIShare
    if not teacher_id:
        return []
    return [row.class_id for row in TeacherAIShare.query.filter_by(
        teacher_id=teacher_id).order_by(TeacherAIShare.class_id).all()]


def _set_teacher_shares(teacher_id, class_ids):
    from app.models import TeacherAIShare
    TeacherAIShare.query.filter_by(teacher_id=teacher_id).delete(
        synchronize_session=False)
    for class_id in sorted(set(class_ids)):
        db.session.add(TeacherAIShare(teacher_id=teacher_id,
                                      class_id=class_id))


def _student_shared_teacher_config(student_id, config):
    """学生所在班级被教师共享时，选择一份可用的教师配置。

    优先级：当前正在上课的教师 → 其余共享教师（按配置更新时间倒序）。
    """
    from app.models import (Student, Teacher, TeacherAIConfig,
                            TeacherAIShare, TeachingSession)
    student = db.session.get(Student, student_id)
    if not student or not student.class_id:
        return None
    shares = TeacherAIShare.query.filter_by(class_id=student.class_id).all()
    if not shares:
        return None
    teacher_ids = sorted({row.teacher_id for row in shares})
    rows = TeacherAIConfig.query.filter(
        TeacherAIConfig.teacher_id.in_(teacher_ids)).all()
    by_teacher = {row.teacher_id: row for row in rows}
    active = TeachingSession.query.filter_by(
        class_id=student.class_id, status='active').order_by(
        TeachingSession.start_time.desc()).first()
    ordered = []
    if active and active.teacher_id in by_teacher:
        ordered.append(active.teacher_id)
    ordered += [tid for tid in sorted(
        by_teacher, key=lambda t: (
            by_teacher[t].updated_at or datetime.min), reverse=True)
        if tid not in ordered]
    for teacher_id in ordered:
        tc = by_teacher.get(teacher_id)
        if not tc or not (tc.api_key and tc.api_url and tc.model):
            continue
        if not _is_safe_outbound_url(tc.api_url):
            continue
        teacher = db.session.get(Teacher, teacher_id)
        return {
            'api_key': tc.api_key, 'api_url': tc.api_url,
            'model': tc.model, 'provider': tc.provider or 'openai',
            'max_tokens': config.max_tokens, 'temperature': config.temperature,
            'needs_dns_pinning': True, 'config_mode': 'teacher_shared',
            'owner_teacher_id': teacher_id,
            'owner_teacher_name': (teacher.display_name or teacher.username
                                   if teacher else ''),
            'vision_enabled': bool(config.vision_enabled),
        }
    return None


def _teacher_student_config_mode(teacher_id):
    """教师为学生选择的配置来源：follow / self。"""
    tc = _teacher_ai_config(teacher_id)
    mode = (getattr(tc, 'student_config_mode', '') or 'follow') if tc else 'follow'
    return mode if mode in ('follow', 'self') else 'follow'


def _student_current_teacher_id(student_id):
    """学生当前“当节上课老师”：优先未下课的 TeachingSession，其次班级任课教师。

    班级有多位任课教师且无上课记录时，优先取最近维护过 AI 配置的教师。
    """
    from app.models import (Student, TeacherAIConfig, TeachingSession,
                            teacher_class)
    student = db.session.get(Student, student_id) if student_id else None
    if not student or not student.class_id:
        return None
    active = (TeachingSession.query.filter(
        TeachingSession.class_id == student.class_id,
        TeachingSession.end_time.is_(None),
        TeachingSession.teacher_id.isnot(None),
    ).order_by(TeachingSession.start_time.desc()).first())
    if active and active.teacher_id:
        return active.teacher_id
    rows = db.session.execute(
        teacher_class.select().where(
            teacher_class.c.class_id == student.class_id)).fetchall()
    ids = {row.teacher_id for row in rows if row.teacher_id}
    if not ids:
        return None
    cfg = (TeacherAIConfig.query.filter(
        TeacherAIConfig.teacher_id.in_(ids))
        .order_by(TeacherAIConfig.updated_at.desc()).first())
    return cfg.teacher_id if cfg else sorted(ids)[0]


def _teacher_ai_config_payload(teacher_id, config):
    """教师本人配置 → 学生可用配置；无完整配置/地址不安全返回 None。"""
    tc = _teacher_ai_config(teacher_id)
    if not tc or not (tc.api_key and tc.api_url and tc.model):
        return None
    if not _is_safe_outbound_url(tc.api_url):
        return None
    from app.models import Teacher
    teacher = db.session.get(Teacher, teacher_id)
    return {
        'api_key': tc.api_key, 'api_url': tc.api_url,
        'model': tc.model, 'provider': tc.provider or 'openai',
        'max_tokens': config.max_tokens, 'temperature': config.temperature,
        'needs_dns_pinning': True, 'config_mode': 'teacher_shared',
        'owner_teacher_id': teacher_id,
        'owner_teacher_name': (teacher.display_name or teacher.username
                               if teacher else ''),
        'vision_enabled': bool(config.vision_enabled),
    }
