# -*- coding: utf-8 -*-
"""AI 生成题目解析（写入复核队列前的能力封装）。

仅负责调用平台已配置的 AI（与 AI 助手同一套配置解析）；生成结果由教师/
管理员在复核队列中审核后才写入 Question.analysis。
"""
from app.extensions import db
from app.models import QuestionAnalysisReview


def _ai_call(provider, api_key, api_url, model, messages, max_tokens,
             temperature, timeout=60, needs_dns_pinning=False,
             deepseek_options=None):
    from app.blueprints.ai import _call_chat
    return _call_chat(provider, api_key, api_url, model, messages,
                      max_tokens, temperature, timeout=timeout,
                      needs_dns_pinning=needs_dns_pinning,
                      deepseek_options=deepseek_options)


def _analysis_prompt(question):
    options = (question.options or '').strip()
    answer = (question.answer or '').strip()
    return (
        '请为下面这道题生成准确、简洁的中文解析（供教师复核后展示给学生）。\n'
        f'题型：{question.question_type}\n'
        f'题干：{(question.content or "")[:4000]}\n'
        + (f'选项：{options[:2000]}\n' if options else '')
        + (f'标准答案：{answer[:1000]}\n' if answer else '')
        + '要求：说明解题思路与关键步骤；不要编造题干外的条件；字数 100–400 字；只输出解析正文。'
    )


def generate_ai_analysis(question):
    """调用已配置 AI 为题目生成解析草稿，返回 (ok, content_or_error)。"""
    from app.blueprints.ai import _resolve_effective_config
    ok, cfg, _status = _resolve_effective_config()
    if not ok:
        return False, cfg
    messages = [
        {'role': 'system', 'content': '你是学科教研助手，擅长编写准确、易懂的题目解析。'},
        {'role': 'user', 'content': _analysis_prompt(question)},
    ]
    # 与 AI 助手使用同一套请求参数（max_tokens/temperature/DeepSeek 安全审核），
    # 避免部分模型（o 系列 / Gemini 3 / DeepSeek 官方）因参数差异返回 400
    try:
        max_tokens = min(int(cfg.get('max_tokens') or 2048), 4096)
    except (TypeError, ValueError):
        max_tokens = 2048
    try:
        temperature = float(cfg.get('temperature'))
    except (TypeError, ValueError):
        temperature = 0.3
    temperature = max(0.0, min(2.0, temperature))
    deepseek_options = None
    try:
        from app.blueprints.ai import _deepseek_tool_config
        deepseek_options = _deepseek_tool_config(
            cfg, cfg.get('model') or '',
            {'deepseek': {'web_search': False, 'read_url': False}})
    except Exception:
        deepseek_options = None
    try:
        result = _ai_call(
            cfg.get('provider') or 'openai', cfg.get('api_key') or '',
            cfg.get('api_url') or '', cfg.get('model') or '', messages,
            max_tokens, temperature, timeout=60,
            needs_dns_pinning=bool(cfg.get('needs_dns_pinning')),
            deepseek_options=deepseek_options)
    except Exception as exc:  # noqa: BLE001 — 上游异常转可读错误
        return False, f'AI 调用异常：{exc}'
    if not result or not result[0]:
        msg = result[1] if result and len(result) > 1 else 'AI 调用失败'
        return False, str(msg or 'AI 调用失败')
    content = (result[1] or '').strip()
    if not content:
        return False, 'AI 未返回解析内容'
    return True, content[:20000]


def create_draft(question, proposed_analysis, source='ai', created_by=''):
    """创建待复核解析草稿（同题已有待复核草稿时更新内容）。"""
    from app.models import Question
    # 行锁串行化同题并发生成，避免产生多条 pending 草稿
    db.session.query(Question).filter(Question.id == question.id).with_for_update().first()
    actor = str(created_by or '')[:80]
    draft = QuestionAnalysisReview.query.filter_by(
        question_id=question.id, status='pending').order_by(
        QuestionAnalysisReview.id.desc()).first()
    if draft is None:
        draft = QuestionAnalysisReview(question_id=question.id,
                                       proposed_analysis=proposed_analysis,
                                       source=str(source or 'ai')[:20],
                                       created_by=actor)
        db.session.add(draft)
    else:
        draft.proposed_analysis = proposed_analysis
        draft.source = str(source or 'ai')[:20]
        draft.created_by = actor
    return draft
