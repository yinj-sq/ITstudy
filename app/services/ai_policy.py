# -*- coding: utf-8 -*-
"""AI 可选策略：本地内容审核、未成年人模式、学生每日上限与页面限定。

自 app.blueprints.ai 拆分；默认均关闭，由学校按需启用。ai 蓝图继续 re-export。
"""
import re

from flask import jsonify, session

from app.models import AIChatMessage


# 教师端开关：学生 AI 对话仅围绕学生设备上的当前页面内容（SystemConfig 键）
STUDENT_PAGE_ONLY_KEY = 'ai_student_page_only'

# ── 可选策略（默认全部关闭）──
# 本地内容审核 / 未成年人保护模式 / 学生每日提问上限均由部署学校按需开启：
# 多数用户已在上游 AI 服务完成内容审核与未成年人保护配置，默认关闭即可复用
# 上游能力；需要额外本地兜底或限流时再在管理端「AI 配置」中开启。
AI_MODERATION_ENABLED_KEY = 'ai_moderation_enabled'
AI_MODERATION_WORDS_KEY = 'ai_moderation_words'
AI_MINOR_MODE_KEY = 'ai_minor_mode_enabled'
AI_STUDENT_DAILY_LIMIT_KEY = 'ai_student_daily_limit'


def _ai_moderation_enabled():
    from app.models import SystemConfig
    return SystemConfig.get_bool(AI_MODERATION_ENABLED_KEY, False)


def _ai_moderation_words():
    from app.models import SystemConfig
    raw = SystemConfig.get(AI_MODERATION_WORDS_KEY) or ''
    words = []
    for part in re.split(r'[\n,，、;；]+', raw):
        word = part.strip()
        if word and word not in words:
            words.append(word)
    return words[:200]


def _moderation_hit(text):
    """命中返回关键词；未开启本地内容审核或未命中返回 None。"""
    if not text or not _ai_moderation_enabled():
        return None
    for word in _ai_moderation_words():
        if word in text:
            return word
    return None


def _ai_minor_mode_active():
    from app.models import SystemConfig
    return SystemConfig.get_bool(AI_MINOR_MODE_KEY, False)


def _student_daily_limit():
    from app.models import SystemConfig
    raw = SystemConfig.get(AI_STUDENT_DAILY_LIMIT_KEY)
    try:
        return max(0, min(int(raw or 0), 10000))
    except (TypeError, ValueError):
        return 0


def _student_daily_limit_exceeded(student_id):
    """学生当日提问条数是否达到可选上限（0=不限；非学生不限制）。"""
    if not student_id or session.get('is_admin') or session.get('is_teacher'):
        return False
    limit = _student_daily_limit()
    if limit <= 0:
        return False
    from datetime import datetime as _dt
    day_start = _dt.now().replace(hour=0, minute=0, second=0, microsecond=0)
    used = AIChatMessage.query.filter(
        AIChatMessage.student_id == student_id,
        AIChatMessage.role == 'user',
        AIChatMessage.created_at >= day_start).count()
    return used >= limit


def _ai_policy_limit_response():
    """学生每日提问上限拦截（可选）：超限返回 429，否则 None。"""
    if _student_daily_limit_exceeded(session.get('student_id')):
        return jsonify({
            'success': False, 'code': 'ai_daily_limit',
            'msg': (f'今日 AI 提问次数已达上限（{_student_daily_limit()} 次），'
                    '请明天再试或请老师调整'),
        }), 429
    return None


_MINOR_MODE_PROMPT = (
    '[未成年人保护模式]（管理员已开启，面向未成年学生）\n'
    '- 使用健康、积极、适龄的语言；不讨论暴力、血腥、色情、赌博、烟酒、'
    '自伤自残等不适宜内容，遇到此类话题温和拒绝并建议向老师或家长求助。\n'
    '- 不索取或引导学生提供真实姓名、住址、电话、照片、账号密码等个人隐私信息。\n'
    '- 回答简洁、聚焦学习，不诱导长时间连续使用。\n'
    '- 教学技能中关于“不直接给答案”的要求仍然有效。'
)


def _student_page_only_active():
    """当前请求者是学生、且教师已开启「仅限当前页面内容」时为 True。

    教师/管理员自己的对话不受限（备课时需要自由提问）。
    """
    if not session.get('student_id') or session.get('is_admin') or session.get('is_teacher'):
        return False
    from app.models import SystemConfig
    return SystemConfig.get_bool(STUDENT_PAGE_ONLY_KEY, False)
