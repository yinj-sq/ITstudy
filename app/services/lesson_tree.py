# -*- coding: utf-8 -*-
"""课堂章节树与资源缓存辅助（自 app.blueprints.resources 拆分）。

包含章节树校验/过滤/默认生成、条目查找与资源级访问校验，以及统一的
学习资源缓存失效入口；resources 蓝图继续 re-export 保持兼容。
"""
import json as _json
import re
import time
import uuid

from flask import session

from app.extensions import cache, db
from app.models import Student, SystemConfig
from app.services.resource_access import (
    student_can_access_resource, teacher_can_use_resource, teacher_can_view)


# 思维导图 / 流程拓扑图画板存于课件目录内的命名前缀（/study 文件卡片与默认
# 章节生成时过滤，不污染既有文件列表）
MINDMAP_PREFIX = 'mindmap-'
FLOW_PREFIX = 'flow-'
_MINDMAP_NAME_RE = re.compile(r'^mindmap-[A-Za-z0-9_\-一-龥]{1,80}\.json$')
_TOOL_DOC_PREFIXES = {'mindmap': MINDMAP_PREFIX, 'flow': FLOW_PREFIX}
_TOOL_DOC_NAME_RE = re.compile(r'^(?:mindmap|flow)-[A-Za-z0-9_\-一-龥]{1,80}\.json$')
_LESSON_KINDS = ('video', 'pptx', 'doc', 'geogebra', 'activity',
                 'survey', 'link')
_DOC_CATEGORIES = ('activity_sheet', 'guide', 'design', 'handout',
                   'exercise', 'answer', 'material', 'other')
_VIDEO_EXTS = {'mp4', 'webm', 'ogv', 'm4v', 'mov', 'avi', 'mkv',
               'mp3', 'wav', 'ogg', 'm4a', 'flac', 'aac', 'opus',
               'weba', 'aiff', 'aif'}
_PPT_EXTS = {'pptx', 'ppt'}

# 电子文档：预览能力分三档——JitViewer 直接预览、图片 / 其他媒体由前端
# 原生展示、其余格式仍可选择但课堂页回退为下载。注意：document_preview.html
# 的 jitSupported 是更宽的预览白名单（活动/作业/网盘入口还覆盖 PPTX/CAD/3D），
# 与本课堂分类清单不再逐项相等；两处同步时以各自用途为准。
_DOC_PREVIEW_EXTS = {
    'pdf', 'docx', 'xlsx', 'xls', 'ofd', 'txt', 'md', 'markdown', 'csv', 'tsv',
    'json', 'jsonc', 'yaml', 'yml',
    'py', 'js', 'mjs', 'cjs', 'jsx', 'ts', 'tsx', 'css', 'scss', 'sass',
    'less', 'styl', 'cs', 'java', 'kt', 'kts', 'go', 'rs', 'c', 'cc', 'cpp',
    'cxx', 'h', 'hpp', 'hh', 'hxx', 'rb', 'php', 'swift', 'sql', 'sh',
    'bash', 'zsh', 'env', 'ini', 'conf', 'toml', 'vue',
}
_DOC_IMAGE_EXTS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'bmp', 'svg'}
_DOC_DOWNLOAD_EXTS = {
    'doc', 'rtf', 'odt', 'ods', 'odp', 'wps', 'et', 'dps', 'docm', 'xlsm',
    'pptm', 'epub', 'mobi', 'azw3', 'tex', 'djvu', 'xps', 'pages', 'numbers',
    'key', 'tiff', 'tif', 'ico', 'log', 'xml',
}
_DOC_EXTS = _DOC_PREVIEW_EXTS | _DOC_IMAGE_EXTS | _DOC_DOWNLOAD_EXTS


def _lesson_file_kind(ext):
    """资源文件扩展名 → 编排条目类型（音频归入 video，沿用课堂播放器）。"""
    ext = (ext or '').lower()
    if ext in _VIDEO_EXTS:
        return 'video'
    if ext in _PPT_EXTS:
        return 'pptx'
    if ext in ('html', 'htm'):
        return 'link'
    if ext == 'ggb':
        return 'geogebra'
    if ext in _DOC_EXTS:
        return 'doc'
    return 'other'


def _lesson_doc_previewable(ext):
    """电子文档是否可在线预览；false 表示仍可加入编排但课堂页回退下载。"""
    return (ext or '').lower() in (_DOC_PREVIEW_EXTS | _DOC_IMAGE_EXTS)


_MINDMAP_MAX_BYTES = 2 * 1024 * 1024


def _lesson_node_id():
    return uuid.uuid4().hex[:12]


def _resource_upload_dir(res):
    """资源对应课件目录名（URL 首段）；外链资源返回 None"""
    url = res.url or ''
    if url.startswith('/static/uploads/'):
        parts = url[len('/static/uploads/'):].split('/')
        if parts and parts[0]:
            return parts[0]
    return None


def _invalidate_study_caches(dir_name=None):
    """资源/文件写路径统一失效缓存：目录文件清单（study:files:<dir>）与
    /study 资源聚合（study:resources:*），两份缓存 TTL 均为 300s。
    同时失效课件鉴权映射 courseware:dir_map（TTL 300s）：上传/设置向导会
    更新 show_in_student / file_permissions，漏删会让隐藏资源/文件直链在
    最长 5 分钟内仍可访问（此前仅 toggle/edit/delete 三处单独删除）。"""
    if dir_name:
        cache.delete(f'study:files:{dir_name}')
    cache.delete('study:resources:student')
    cache.delete('study:resources:classroom')
    cache.set('study:resources:scope:version', time.time_ns(), timeout=86400)
    cache.delete('courseware:dir_map')


def _sanitize_lesson_tree(data, dir_name=''):
    """校验并规范化课堂编排树（白名单字段 + 路径安全）。返回 (tree, err)"""
    if not isinstance(data, list) or not data:
        return None, '章节树不能为空'

    def _safe_node_id(raw):
        # id 用于前端 querySelector 高亮：白名单字符集，防注入选择器与
        # 重复 id 导致的高亮错位；不满足则重新生成
        raw = str(raw or '').strip()
        return raw if re.match(r'^[A-Za-z0-9_-]{1,64}$', raw) else _lesson_node_id()

    def clean_section(node, depth):
        if depth > 3:
            return None, '章节嵌套层级过深（最多 3 层）'
        if not isinstance(node, dict):
            return None, '章节节点格式错误'
        title = str(node.get('title') or '').strip()[:100]
        if not title:
            return None, '章节标题不能为空'
        children_in = node.get('children') if isinstance(node.get('children'), list) else []
        items_in = node.get('items') if isinstance(node.get('items'), list) else []
        if len(children_in) + len(items_in) > 100:
            return None, '单章节子节点过多'
        clean = {'id': _safe_node_id(node.get('id')),
                 'title': title, 'type': 'section',
                 'children': [], 'items': []}
        for ch in children_in[:100]:
            c, err = clean_section(ch, depth + 1)
            if err:
                return None, err
            clean['children'].append(c)
        for it in items_in[:100]:
            if not isinstance(it, dict):
                return None, '条目格式错误'
            it_title = str(it.get('title') or '').strip()[:100]
            kind = it.get('kind')
            if not it_title or kind not in _LESSON_KINDS:
                return None, f'条目「{it_title}」缺少标题或类型不合法'
            src = str(it.get('src') or '').strip()
            if kind in ('video', 'pptx', 'doc', 'geogebra'):
                # 课件目录内相对路径：禁绝对路径 / 目录穿越
                src = src.replace('\\', '/')
                if (not src or src.startswith('/') or '..' in src.split('/')
                        or '\x00' in src):
                    return None, f'条目「{it_title}」文件路径不合法'
                if kind == 'geogebra' and not src.lower().endswith('.ggb'):
                    return None, f'条目「{it_title}」必须是 .ggb 课件'
            elif kind == 'link':
                if not (src.startswith('http://') or src.startswith('https://')
                        or (src.startswith('/') and not src.startswith('//'))):
                    # 课件相对路径（html/htm 课件）：校验后规范化为站内绝对
                    # 路径，否则课堂页 iframe 会以课堂页 URL 为基准解析 → 404
                    src = src.replace('\\', '/')
                    if (not src or '..' in src.split('/') or '\x00' in src
                            or not dir_name):
                        return None, f'条目「{it_title}」链接不合法'
                    src = f'/static/uploads/{dir_name}/{src}'
            else:  # activity
                src = ''
            item = {'id': _safe_node_id(it.get('id')),
                    'title': it_title, 'kind': kind, 'src': src}
            if kind == 'link' and it.get('purpose') == 'quickform_results':
                from urllib.parse import urlparse as _urlparse
                parsed_src = _urlparse(src)
                if (parsed_src.scheme not in ('http', 'https')
                        or not parsed_src.netloc):
                    return None, f'条目「{it_title}」的 QuickForm 地址不合法'
                item['purpose'] = 'quickform_results'
                item['open_mode'] = ('embed' if it.get('open_mode') == 'embed'
                                     else 'newtab')
            if kind == 'doc':
                item['doc_category'] = (it.get('doc_category')
                                        if it.get('doc_category') in _DOC_CATEGORIES
                                        else 'guide')
            if kind == 'activity':
                try:
                    item['activity_id'] = int(it.get('activity_id') or 0)
                except (TypeError, ValueError):
                    item['activity_id'] = 0
            vis = it.get('visible') if isinstance(it.get('visible'), dict) else {}
            item['visible'] = {'teacher': vis.get('teacher', True) is not False,
                               'student': vis.get('student', True) is not False}
            clean['items'].append(item)
        return clean, None

    out = []
    for node in data[:60]:
        c, err = clean_section(node, 1)
        if err:
            return None, err
        out.append(c)
    return out, None


def _filter_lesson_tree(tree, is_teacher):
    """按角色过滤章节树：学生端剔除 visible.student=false 的条目及空章节。
    服务端过滤（学生收不到隐藏节点），而非前端隐藏。"""
    def filt(node):
        items = [it for it in node.get('items', [])
                 if is_teacher or (it.get('visible') or {}).get('student', True)]
        children = [c for c in (filt(ch) for ch in node.get('children', [])) if c]
        if not items and not children:
            return None
        out = dict(node)
        out['items'] = items
        out['children'] = children
        return out
    return [c for c in (filt(n) for n in (tree or [])) if c]


def _lesson_resource_accessible(res, is_teacher):
    """课堂页/课堂条目文件的统一资源级访问校验。

    学生按「任课教师范围 + 公开/内置」；教师按可见/课堂授权。管理员恒真。
    与 study_lesson 原内联判断保持同一口径，供条目文件路由复用。
    """
    from app.services.intro_plugins import is_dormant_intro_plugin_resource
    if is_dormant_intro_plugin_resource(res):
        return False
    if not is_teacher:
        sid = session.get('student_id')
        if sid:
            student = db.session.get(Student, sid)
            return bool(student_can_access_resource(res, student))
        return bool(res.show_in_student and
                    SystemConfig.get_bool('courseware_public_enabled', True))
    if session.get('is_teacher') and not session.get('is_admin'):
        mode = session.get('teacher_mode') or 'edit'
        public_ok = bool(res.show_in_classroom and
                         teacher_can_use_resource(res,
                                                  session.get('teacher_id')))
        return bool(public_ok or teacher_can_view(
            res, session.get('teacher_id'), is_admin=False, mode=mode))
    return True


def _find_lesson_item(res, item_id, is_teacher):
    """在资源自定义章节树中查找可播放的条目（含角色可见性校验）。

    仅自定义树（lesson_tree 非空）允许通过条目 id 定位：默认树的条目 id
    每次渲染随机生成，无法跨请求复用。活动/问卷条目没有文件，返回 None。
    """
    if not res.lesson_tree:
        return None
    try:
        tree = _json.loads(res.lesson_tree)
    except Exception:
        return None
    want = str(item_id or '')
    found = None

    def walk(nodes):
        nonlocal found
        if found is not None:
            return
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            for it in node.get('items') or []:
                if not isinstance(it, dict):
                    continue
                if str(it.get('id') or '') != want:
                    continue
                if it.get('kind') not in ('video', 'pptx', 'doc',
                                          'geogebra', 'link'):
                    return
                vis = it.get('visible') if isinstance(it.get('visible'), dict) else {}
                if not is_teacher and vis.get('student', True) is False:
                    return
                if is_teacher and not (session.get('is_admin')
                                       or vis.get('teacher', True) is not False):
                    return
                found = it
                return
            walk(node.get('children'))

    walk(tree if isinstance(tree, list) else [])
    return found
