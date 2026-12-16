# -*- coding: utf-8 -*-
"""DeepSeek 全家桶辅助：官方地址识别、文件白名单、联网工具事件与引用整理。

自 app.blueprints.ai 拆分；ai 蓝图继续 re-export 保持兼容。
"""
import re

from flask import current_app


# ═══════════════════════════════════════════════════════════════
#  DeepSeek 全家桶能力（官方 api.deepseek.com + deepseek-flash）
# ═══════════════════════════════════════════════════════════════

_DEEPSEEK_HOST = 'api.deepseek.com'
_DEEPSEEK_FILE_ID_RE = re.compile(r'^file-api-[A-Za-z0-9-]{8,80}$')
_DEEPSEEK_FILE_MAX = 20
_DEEPSEEK_FILE_MAX_BYTES = 100 * 1024 * 1024
_DEEPSEEK_AUDIO_MAX_BYTES = 8 * 1024 * 1024
_DEEPSEEK_TTS_MAX_CHARS = 10000
_DEEPSEEK_TTS_MAX_BYTES = 32 * 1024 * 1024
_DEEPSEEK_FILES_CACHE_PREFIX = 'deepseek_files:'
_DEEPSEEK_FILES_TTL = 24 * 3600
_DEEPSEEK_DOC_EXTS = {
    'pdf', 'doc', 'docx', 'ppt', 'pptx',
    'png', 'jpg', 'jpeg', 'webp', 'gif', 'bmp', 'tif', 'tiff',
}
# 纯文本/表格/电子书走 user_data，不计解析费；其余走图文解析。
_DEEPSEEK_USER_DATA_EXTS = {
    'txt', 'md', 'markdown', 'csv', 'json', 'log', 'html', 'htm',
    'xml', 'yaml', 'yml', 'py', 'js', 'ts', 'java', 'c', 'cpp', 'h',
    'xlsx', 'xls', 'epub', 'mobi',
}


def _deepseek_root(api_url):
    """返回 DeepSeek 官方根地址（去掉 /v1）；非官方或 Anthropic 协议返回 None。"""
    from urllib.parse import urlparse
    try:
        parsed = urlparse((api_url or '').strip())
    except Exception:
        return None
    if parsed.scheme not in ('http', 'https'):
        return None
    if (parsed.hostname or '').lower() != _DEEPSEEK_HOST:
        return None
    path = (parsed.path or '').rstrip('/')
    if path.endswith('/anthropic'):
        return None
    if path.endswith('/v1'):
        path = path[:-3]
    if path not in ('', '/'):
        return None
    return 'https://' + _DEEPSEEK_HOST


def _deepseek_capabilities(cfg, model=None):
    """当前生效配置是否具备 DeepSeek 全家桶能力。

    仅 OpenAI 兼容协议 + 官方 api.deepseek.com + deepseek-flash 支持
    服务端联网工具、文件输入与安全审核；ASR/TTS/Files 独立接口只要求
    官方地址（见各接口）。返回 None 表示不可用。
    """
    if not cfg or (cfg.get('provider') or 'openai') != 'openai':
        return None
    if not _deepseek_root(cfg.get('api_url')):
        return None
    model_name = (model or cfg.get('model') or '').strip()
    if not model_name.lower().startswith('deepseek-flash'):
        return None
    return {'root': _deepseek_root(cfg.get('api_url')), 'model': model_name}


def _deepseek_tool_config(cfg, model, data):
    """解析前端 DeepSeek 工具开关（非官方配置时忽略并返回 None）。"""
    caps = _deepseek_capabilities(cfg, model)
    if not caps:
        return None
    ds = data.get('deepseek') if isinstance(data.get('deepseek'), dict) else {}
    web_search = bool(ds.get('web_search'))
    read_url = bool(ds.get('read_url', True))
    return {
        'enabled': True,
        'root': caps['root'],
        'web_search': web_search,
        'read_url': read_url,
        # 对外提供服务的合规要求：DeepSeek 官方请求默认开启基础风控。
        'safety': True,
    }


def _parse_deepseek_files(raw, actor):
    """校验前端回传的 file_id 列表，返回 (files, error)。

    只接受本进程内由当前 actor 上传过的 file_id（缓存白名单），防止
    伪造/跨用户引用他人文档；最多 20 个。
    """
    if raw in (None, []):
        return [], None
    if not isinstance(raw, list):
        return [], '文件参数格式无效'
    if len(raw) > _DEEPSEEK_FILE_MAX:
        return [], f'一次最多引用 {_DEEPSEEK_FILE_MAX} 个文件'
    allowed = set()
    try:
        from app.extensions import cache
        allowed = set(cache.get(_DEEPSEEK_FILES_CACHE_PREFIX + actor) or [])
    except Exception:
        allowed = set()
    files, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            return [], '文件参数格式无效'
        file_id = item.get('id') or item.get('file_id') or ''
        name = item.get('name') or ''
        purpose = item.get('purpose') or ''
        if not isinstance(file_id, str) or not _DEEPSEEK_FILE_ID_RE.match(file_id):
            return [], '文件标识无效，请重新上传'
        if file_id in seen:
            continue
        if file_id not in allowed:
            return [], '文件已失效或不属于当前会话，请重新上传'
        if not isinstance(name, str) or len(name) > 200:
            name = '上传文件'
        if purpose not in ('text_recognition', 'rich_layout_recognition',
                           'user_data'):
            purpose = 'rich_layout_recognition'
        seen.add(file_id)
        files.append({'id': file_id, 'name': name, 'purpose': purpose})
    return files, None


def _remember_deepseek_file(actor, file_id):
    """把上传成功的 file_id 记入当前 actor 的短期白名单（24 小时）。"""
    try:
        from app.extensions import cache
        key = _DEEPSEEK_FILES_CACHE_PREFIX + actor
        items = list(cache.get(key) or [])
        if file_id not in items:
            items.append(file_id)
        cache.set(key, items[-100:], timeout=_DEEPSEEK_FILES_TTL)
    except Exception:
        current_app.logger.warning('DeepSeek 文件白名单缓存失败', exc_info=True)


def _deepseek_file_purpose(filename):
    ext = (filename.rsplit('.', 1)[-1] if '.' in filename else '').lower()
    if ext in _DEEPSEEK_USER_DATA_EXTS:
        return 'user_data'
    if ext in _DEEPSEEK_DOC_EXTS:
        return 'rich_layout_recognition'
    return None


def _deepseek_error_message(message):
    """把上游安全审核/限额错误翻译成课堂可读提示。"""
    text = str(message or '')
    if 'Content Exists Risk' in text:
        return '内容未通过安全审核，请调整问题后重试'
    if 'rate limit' in text.lower() or '429' in text:
        return 'DeepSeek 服务繁忙或超出限额，请稍后重试'
    return text


def _deepseek_source_list(calls, annotations):
    """从 server_tool_calls / annotations 收集引用来源（去重）。"""
    sources, seen = [], set()

    def _add(url, title):
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
            return
        if url in seen:
            return
        seen.add(url)
        sources.append({'url': url,
                        'title': title if isinstance(title, str) else ''})

    if isinstance(calls, list):
        for step in calls:
            if not isinstance(step, dict):
                continue
            for call in step.get('calls') or []:
                if not isinstance(call, dict):
                    continue
                for src in call.get('sources') or []:
                    if isinstance(src, dict):
                        _add(src.get('url'), src.get('title'))
                page = call.get('page')
                if isinstance(page, dict):
                    _add(page.get('url'), page.get('title'))
    if isinstance(annotations, list):
        for ann in annotations:
            if not isinstance(ann, dict):
                continue
            citation = ann.get('url_citation') or {}
            if isinstance(citation, dict):
                _add(citation.get('url'), citation.get('title'))
    return sources


def _deepseek_tool_event(event):
    """把 Chat Completions 的 server_tool_event 转成前端可显示的状态。"""
    if not isinstance(event, dict):
        return None
    phase = event.get('type')
    call = event.get('call') if isinstance(event.get('call'), dict) else {}
    action = call.get('action') if isinstance(call.get('action'), dict) else {}
    kind = call.get('kind') or action.get('type') or ''
    if phase == 'started':
        labels = {'search': '正在联网搜索…', 'deep_search': '正在深度搜索…',
                  'image_search': '正在搜索图片…', 'read_link': '正在阅读链接…',
                  'open_page': '正在打开网页…', 'find_in_page': '正在页内查找…'}
        label = labels.get(kind or action.get('type'), '正在使用联网工具…')
    elif phase == 'completed':
        label = '联网工具已完成' if call.get('status') == 'completed' else '联网工具未完成'
    else:
        return None
    return {'phase': phase, 'kind': kind, 'label': label,
            'url': action.get('url') or '', 'status': call.get('status') or ''}
