# -*- coding: utf-8 -*-
"""Introduction/ 学习资源插件：启动扫描、清单解析、通用下发与注入。

插件契约：``Introduction/<目录>/plugin.json`` + 入口 ``index.html``。
启动时由 ``create_app()`` 调用 :func:`load_intro_plugins` 扫描生成注册表
（``app.extensions['intro_plugins']``），随后自动注册访问路由、幂等种子
内置资源，并把检测到的插件暴露给「学习资源」二级导航。目录移入/移出
后重启即完成插拔，无需改代码。

所有由插件下发的 HTML 都会在响应期统一注入平台的 AI 助手入口、
「返回 ITstudy」悬浮标签与版权声明；站点特有的路径改写 / SPA 回退 /
根级别名 / 瓦片服务均由清单声明，引擎通用实现。
"""
import fnmatch
import json
import logging
import os
import re
import struct
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zlib
from dataclasses import dataclass, field

from flask import Response, abort, request, send_from_directory, session

MANIFEST_NAME = 'plugin.json'
AI_SCRIPT = '/static/js/intro-ai.js'

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_log = logging.getLogger(__name__)

_ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


@dataclass
class IntroPlugin:
    id: str
    builtin_key: str
    title: str
    subject: str
    icon: str
    url_prefix: str
    order: int
    entry: str
    directory: str
    root_aliases: list = field(default_factory=list)
    path_prefix_rewrites: list = field(default_factory=list)
    file_rewrites: list = field(default_factory=list)
    random_uuid_polyfill_files: list = field(default_factory=list)
    fixed_overlay_files: list = field(default_factory=list)
    spa_exact: set = field(default_factory=set)
    spa_prefixes: list = field(default_factory=list)
    spa_entry: str = ''
    spa_fallbacks: list = field(default_factory=list)
    tiles: dict = field(default_factory=dict)


# ── 清单解析与启动扫描 ────────────────────────────────────────

def _norm_url_prefix(raw, what):
    prefix = str(raw or '').strip()
    if (not prefix.startswith('/') or prefix == '/' or '\\' in prefix
            or '//' in prefix or '..' in prefix.split('/')):
        raise ValueError(f'{what} 不合法: {raw!r}')
    if not prefix.endswith('/'):
        prefix += '/'
    return prefix


def _norm_rel_path(raw, what, dir_mode=False):
    value = str(raw or '').strip()
    if not value or '\\' in value or '//' in value or '..' in value.split('/'):
        raise ValueError(f'{what} 不合法: {raw!r}')
    value = value.strip('/')
    if not value:
        raise ValueError(f'{what} 不合法: {raw!r}')
    return value + '/' if dir_mode else value


def _build_plugin(folder, data):
    if not isinstance(data, dict):
        raise ValueError('清单必须是 JSON 对象')
    for key in ('id', 'builtin_key', 'title', 'subject', 'url_prefix'):
        if not str(data.get(key) or '').strip():
            raise ValueError(f'缺少必填字段 {key}')
    pid = str(data['id']).strip()
    builtin_key = str(data['builtin_key']).strip()
    if not _ID_RE.match(pid) or not _ID_RE.match(builtin_key):
        raise ValueError('id / builtin_key 仅允许字母数字下划线连字符')
    try:
        order = int(data.get('order', 100))
    except (TypeError, ValueError):
        raise ValueError('order 必须是整数')
    entry = _norm_rel_path(data.get('entry') or 'index.html', 'entry')

    aliases = []
    raw_aliases = data.get('root_aliases') or []
    if not isinstance(raw_aliases, list):
        raise ValueError('root_aliases 必须是数组')
    for item in raw_aliases:
        if not isinstance(item, dict):
            raise ValueError('root_aliases 条目必须是对象')
        aliases.append({
            'url_prefix': _norm_url_prefix(item.get('url_prefix'),
                                           'root_aliases.url_prefix'),
            'dir': _norm_rel_path(item.get('dir') or '',
                                  'root_aliases.dir', dir_mode=True),
            'allow_html': bool(item.get('allow_html', True)),
        })

    prefix_rewrites = []
    for item in data.get('path_prefix_rewrites') or []:
        if not isinstance(item, dict) or not item.get('from') or not item.get('to'):
            raise ValueError('path_prefix_rewrites 条目缺少 from/to')
        prefix_rewrites.append({'from': str(item['from']),
                                'to': str(item['to'])})

    file_rewrites = []
    for item in data.get('file_rewrites') or []:
        if (not isinstance(item, dict) or not item.get('file')
                or not item.get('old') or 'new' not in item):
            raise ValueError('file_rewrites 条目缺少 file/old/new')
        file_rewrites.append({
            'file': _norm_rel_path(item['file'], 'file_rewrites.file'),
            'old': str(item['old']),
            'new': str(item['new']),
        })

    def _patterns(key):
        value = data.get(key) or []
        if not isinstance(value, list):
            raise ValueError(f'{key} 必须是数组')
        return [_norm_rel_path(v, key) for v in value]

    spa = data.get('spa_routes') or {}
    if not isinstance(spa, dict):
        raise ValueError('spa_routes 必须是对象')
    spa_exact = set(str(x).strip('/') for x in (spa.get('exact') or [])
                    if str(x).strip('/'))
    spa_prefixes = [str(x).strip('/') + '/' for x in (spa.get('prefixes') or [])
                    if str(x).strip('/')]
    spa_entry = (_norm_rel_path(spa.get('entry'), 'spa_routes.entry')
                 if spa.get('entry') else '')

    spa_fallbacks = []
    for item in data.get('spa_fallbacks') or []:
        if not isinstance(item, dict) or not item.get('prefix') or not item.get('shell'):
            raise ValueError('spa_fallbacks 条目缺少 prefix/shell')
        spa_fallbacks.append({
            'prefix': _norm_rel_path(item['prefix'], 'spa_fallbacks.prefix',
                                     dir_mode=True),
            'shell': _norm_rel_path(item['shell'], 'spa_fallbacks.shell'),
        })

    tiles = data.get('tiles') or {}
    if tiles:
        if not isinstance(tiles, dict):
            raise ValueError('tiles 必须是对象')
        tiles = {
            'path_prefix': _norm_rel_path(tiles.get('path_prefix'),
                                          'tiles.path_prefix', dir_mode=True),
            'cache_dir': _norm_rel_path(tiles.get('cache_dir'),
                                        'tiles.cache_dir', dir_mode=True),
            'allowed_hosts': [str(h).lower().strip()
                              for h in (tiles.get('allowed_hosts') or [])
                              if str(h).strip()],
            'fetch_timeout': int(tiles.get('fetch_timeout', 6)),
            'retry_after': int(tiles.get('retry_after', 600)),
        }

    return IntroPlugin(
        id=pid,
        builtin_key=builtin_key,
        title=str(data['title']).strip(),
        subject=str(data['subject']).strip(),
        icon=str(data.get('icon') or 'fa-book-open').strip(),
        url_prefix=_norm_url_prefix(data['url_prefix'], 'url_prefix'),
        order=order,
        entry=entry,
        directory=folder,
        root_aliases=aliases,
        path_prefix_rewrites=prefix_rewrites,
        file_rewrites=file_rewrites,
        random_uuid_polyfill_files=_patterns('random_uuid_polyfill_files'),
        fixed_overlay_files=_patterns('fixed_overlay_files'),
        spa_exact=spa_exact,
        spa_prefixes=spa_prefixes,
        spa_entry=spa_entry,
        spa_fallbacks=spa_fallbacks,
        tiles=tiles,
    )


def discover_intro_plugins(root):
    """扫描 ``root`` 下所有含 ``plugin.json`` 的子目录，返回有效插件列表。"""
    plugins = []
    if not root or not os.path.isdir(root):
        return plugins
    seen_ids = set()
    used_prefixes = set()
    for name in sorted(os.listdir(root)):
        if name.startswith('.') or name == '__pycache__':
            continue
        folder = os.path.join(root, name)
        if not os.path.isdir(folder):
            continue
        manifest_path = os.path.join(folder, MANIFEST_NAME)
        if not os.path.isfile(manifest_path):
            continue
        try:
            with open(manifest_path, encoding='utf-8') as f:
                data = json.load(f)
            plugin = _build_plugin(folder, data)
        except Exception as exc:
            _log.warning('跳过无效的 Introduction 插件 %s: %s', name, exc)
            continue
        if plugin.id in seen_ids:
            _log.warning('跳过重复 id 的 Introduction 插件 %s', name)
            continue
        prefixes = [plugin.url_prefix] + [a['url_prefix']
                                          for a in plugin.root_aliases]
        if any(p in used_prefixes for p in prefixes):
            _log.warning('跳过路径前缀冲突的 Introduction 插件 %s', name)
            continue
        if not os.path.isfile(os.path.join(folder, *plugin.entry.split('/'))):
            _log.warning('跳过缺少入口文件 %s 的 Introduction 插件 %s',
                         plugin.entry, name)
            continue
        seen_ids.add(plugin.id)
        used_prefixes.update(prefixes)
        plugins.append(plugin)
    plugins.sort(key=lambda p: (p.order, p.id))
    return plugins


def load_intro_plugins(app, root=None):
    """启动时扫描 Introduction 目录并把注册表挂到 ``app.extensions``。"""
    if root is None:
        root = (os.environ.get('ITSTUDY_INTRO_PLUGINS_DIR')
                or os.path.join(_BASE, 'Introduction'))
    plugins = discover_intro_plugins(root)
    app.extensions['intro_plugins'] = plugins
    for plugin in plugins:
        app.logger.info('检测到学习资源插件：%s（%s）-> %s',
                        plugin.title, plugin.directory, plugin.url_prefix)
    return plugins


def get_intro_plugins():
    try:
        from flask import current_app
        plugins = current_app.extensions.get('intro_plugins')
    except RuntimeError:
        return []
    return plugins or []


def plugin_for_builtin_key(key):
    if not key:
        return None
    for plugin in get_intro_plugins():
        if plugin.builtin_key == key:
            return plugin
    return None


def intro_plugin_for_resource(res):
    if isinstance(res, dict):
        key = res.get('builtin_key')
    else:
        key = getattr(res, 'builtin_key', None)
    return plugin_for_builtin_key(key)


plugin_for_resource = intro_plugin_for_resource


def list_intro_plugin_paths():
    paths = []
    for plugin in get_intro_plugins():
        prefixes = [plugin.url_prefix] + [a['url_prefix']
                                          for a in plugin.root_aliases]
        for prefix in prefixes:
            if prefix not in paths:
                paths.append(prefix)
    return paths


def _path_under(path, prefix):
    if not path or not prefix:
        return False
    return path == prefix.rstrip('/') or path.startswith(prefix)


def is_intro_plugin_path(path):
    for plugin in get_intro_plugins():
        if _path_under(path, plugin.url_prefix):
            return True
        for alias in plugin.root_aliases:
            if _path_under(path, alias['url_prefix']):
                return True
    return False


def intro_plugin_label_for_endpoint(endpoint):
    if not endpoint or not endpoint.startswith('intro_'):
        return None
    pid = endpoint.split('.', 1)[0][len('intro_'):]
    for plugin in get_intro_plugins():
        if plugin.id == pid:
            return plugin.title
    return None


# ── 休眠插件识别（目录已移除但 DB 仍有种子资源）────────────────

KNOWN_REGISTRY_KEY = 'intro_plugins_registry'
# 插件化之前版本内置的初识化学：升级后即使目录尚未迁入 Introduction/，
# 也要把残留资源识别为插件管理，避免它在学习资源里继续显示。
_LEGACY_INTRO_PLUGINS = {
    'chem_intro': {
        'id': 'chemistry', 'title': '初识化学', 'subject': '化学',
        'url_prefix': '/chem-intro/',
    },
}


def _read_known_registry():
    from app.models import SystemConfig
    stored = {}
    try:
        raw = SystemConfig.get(KNOWN_REGISTRY_KEY)
        loaded = json.loads(raw) if raw else {}
        if isinstance(loaded, dict):
            stored = {str(k): v for k, v in loaded.items()
                      if isinstance(v, dict)}
    except Exception:
        stored = {}
    for key, info in _LEGACY_INTRO_PLUGINS.items():
        stored.setdefault(key, dict(info))
    for plugin in get_intro_plugins():
        stored[plugin.builtin_key] = {
            'id': plugin.id, 'title': plugin.title,
            'subject': plugin.subject, 'url_prefix': plugin.url_prefix,
        }
    return stored


def refresh_known_intro_registry():
    """启动种子阶段同步插件登记表（只增不删，供插件移除后识别休眠资源）。"""
    from flask import current_app
    from app.extensions import db
    from app.models import SystemConfig
    data = _read_known_registry()
    serialized = json.dumps(data, ensure_ascii=False, sort_keys=True)
    try:
        if SystemConfig.get(KNOWN_REGISTRY_KEY) != serialized:
            SystemConfig.set(KNOWN_REGISTRY_KEY, serialized)
            db.session.commit()
    except Exception:
        db.session.rollback()
    current_app.extensions['intro_plugin_known'] = data
    return data


def known_intro_plugins():
    try:
        from flask import current_app
        known = current_app.extensions.get('intro_plugin_known')
        if known is not None:
            return known
    except RuntimeError:
        pass
    try:
        return _read_known_registry()
    except Exception:
        return dict(_LEGACY_INTRO_PLUGINS)


def is_dormant_intro_plugin_resource(res):
    """资源由学习资源插件管理，但对应插件当前未检测到。"""
    if res is None or not getattr(res, 'is_builtin', False):
        return False
    key = getattr(res, 'builtin_key', None) or ''
    url = getattr(res, 'url', None) or ''
    if key and plugin_for_builtin_key(key):
        return False
    for plugin in get_intro_plugins():
        if url and _path_under(url, plugin.url_prefix):
            return False
    known = known_intro_plugins()
    if key and key in known:
        return True
    if url:
        for info in known.values():
            prefix = info.get('url_prefix') or ''
            if prefix and _path_under(url, prefix):
                return True
    return False


def dormant_intro_subject_names():
    """未安装插件专属的学科名（用于从学科侧栏隐藏空分类）。"""
    known = known_intro_plugins()
    active = get_intro_plugins()
    active_keys = {p.builtin_key for p in active}
    active_prefixes = [p.url_prefix for p in active]
    names = set()
    for key, info in known.items():
        if key in active_keys:
            continue
        prefix = info.get('url_prefix') or ''
        if any(prefix and (_path_under(prefix, ap) or _path_under(ap, prefix))
               for ap in active_prefixes):
            continue
        subject = info.get('subject')
        if subject:
            names.add(subject)
    return names


# ── 内置资源种子 ──────────────────────────────────────────────

def _suppressed(key):
    from app.models import SystemConfig
    return SystemConfig.get(f'builtin_suppressed:{key}') == '1'


def _default_lesson_tree(plugin):
    return [{
        'id': uuid.uuid4().hex[:12], 'title': plugin.title,
        'type': 'section', 'children': [], 'items': [{
            'id': uuid.uuid4().hex[:12],
            'title': f'{plugin.title} · 离线学习站',
            'kind': 'link', 'src': plugin.url_prefix,
            'visible': {'teacher': True, 'student': True},
        }],
    }]


def ensure_intro_plugin_resource(plugin):
    """幂等创建/修复插件对应的内置资源行（同时是授权锚点）。"""
    from app.extensions import db
    from app.models import Resource, Subject
    from app.utils import invalidate_lookup_cache

    if _suppressed(plugin.builtin_key):
        return 0
    row = Resource.query.filter_by(
        builtin_key=plugin.builtin_key).order_by(Resource.id).first()
    subject = None
    if row is not None and row.subject_id:
        subject = db.session.get(Subject, row.subject_id)
    if subject is None:
        subject = Subject.query.filter_by(name=plugin.subject).first()
    subject_created = subject is None
    if subject_created:
        max_order = db.session.query(
            db.func.max(Subject.sort_order)).scalar() or 0
        subject = Subject(name=plugin.subject, sort_order=max_order + 1)
        db.session.add(subject)
        db.session.flush()

    changed = int(subject_created)
    if row is None:
        row = Resource(
            title=plugin.title, url=plugin.url_prefix, subject_id=subject.id,
            creator_type='admin', creator_name='系统内置',
            is_builtin=True, builtin_key=plugin.builtin_key, is_public=False,
            show_in_student=True, show_in_classroom=True, quiz_mode='none',
            lesson_tree=json.dumps(_default_lesson_tree(plugin),
                                   ensure_ascii=False))
        db.session.add(row)
        db.session.flush()
        changed += 1
    else:
        if not row.is_builtin:
            row.is_builtin = True
            changed += 1
        if row.is_public:
            row.is_public = False
            changed += 1
        if row.subject_id is None:
            row.subject_id = subject.id
            changed += 1
        if not row.lesson_tree:
            row.lesson_tree = json.dumps(_default_lesson_tree(plugin),
                                         ensure_ascii=False)
            changed += 1
    db.session.commit()
    if subject_created:
        invalidate_lookup_cache('subjects')
    if changed:
        from app.blueprints.resources import _invalidate_study_caches
        _invalidate_study_caches()
    return changed


def ensure_intro_plugin_resources():
    try:
        refresh_known_intro_registry()
    except Exception:
        _log.warning('学习资源插件登记表刷新失败', exc_info=True)
    total = 0
    for plugin in get_intro_plugins():
        total += ensure_intro_plugin_resource(plugin)
    # 插件目录增删后重启：清掉可能持久化的学习资源列表缓存，避免休眠插件
    # 资源残留到缓存 TTL 结束。
    try:
        from app.blueprints.resources import _invalidate_study_caches
        _invalidate_study_caches()
    except Exception:
        pass
    return total


# ── 访问控制与导航可见性 ──────────────────────────────────────

def _anchor_resource(plugin):
    from app.models import Resource
    return Resource.query.filter_by(
        builtin_key=plugin.builtin_key, is_builtin=True).order_by(
            Resource.id).first()


def require_plugin_access(plugin):
    """管理员、被授权教师、被授权教师的班级学生放行；未登录匿名放行。

    匿名放行原因：插件页由 CSP sandbox 隔离为 opaque origin，页内子资源请求
    不带 SameSite=Lax 会话 cookie——若对未登录请求做 302/403，子资源全部
    加载失败（排版混乱）。插件内容是公开的第三方教育内容，匿名可访问；
    已登录用户仍按平台内授权规则校验（见下）。
    """
    if not (session.get('is_admin') or session.get('is_teacher')
            or session.get('student_id')):
        return  # 匿名访问公开插件内容
    if session.get('is_admin'):
        return
    res = _anchor_resource(plugin)
    if res is None:
        abort(404)
    if session.get('is_teacher'):
        from app.services.resource_access import teacher_can_use_resource
        teacher_id = session.get('teacher_id')
        if teacher_id and teacher_can_use_resource(res, teacher_id):
            return
    if session.get('student_id'):
        from app.extensions import db
        from app.models import Student
        from app.services.resource_access import student_can_access_resource
        student = db.session.get(Student, session['student_id'])
        if student and student_can_access_resource(res, student):
            return
    abort(403)


def visible_intro_nav_plugins():
    """当前会话在「学习资源」二级导航中可见的插件列表（按 order 排序）。"""
    from app.extensions import db
    from app.models import Resource, Student
    from app.services.resource_access import (student_can_access_resource,
                                               teacher_can_use_resource)

    plugins = get_intro_plugins()
    if not plugins:
        return []
    rows = Resource.query.filter(
        Resource.builtin_key.in_([p.builtin_key for p in plugins]),
        Resource.is_builtin.is_(True)).all()
    by_key = {}
    for row in rows:
        by_key.setdefault(row.builtin_key, row)

    is_admin = bool(session.get('is_admin'))
    teacher_id = (session.get('teacher_id')
                  if session.get('is_teacher') else None)
    student_id = session.get('student_id')
    student = db.session.get(Student, student_id) if student_id else None

    items = []
    for plugin in plugins:
        res = by_key.get(plugin.builtin_key)
        if res is None:
            continue
        if is_admin:
            ok = True
        elif teacher_id:
            ok = teacher_can_use_resource(res, teacher_id)
        elif student:
            ok = student_can_access_resource(res, student)
        else:
            ok = False
        if ok:
            items.append({
                'id': plugin.id,
                'builtin_key': plugin.builtin_key,
                'title': plugin.title,
                'url_prefix': plugin.url_prefix,
                'icon': plugin.icon,
                'order': plugin.order,
            })
    return items


# ── 响应期注入与改写 ──────────────────────────────────────────

_BACK_LINK = (
    '<style>#introBack{position:fixed;left:20px;bottom:20px;z-index:9997;'
    'display:inline-flex;align-items:center;gap:6px;padding:9px 15px;'
    'border-radius:999px;background:rgba(15,23,42,.82);color:#fff;'
    'font:600 14px/1.2 -apple-system,BlinkMacSystemFont,"Segoe UI",'
    '"Microsoft YaHei",sans-serif;text-decoration:none;'
    'box-shadow:0 6px 18px rgba(15,23,42,.35);border:1px solid rgba(255,255,255,.28);'
    'backdrop-filter:blur(8px)}#introBack:hover{background:rgba(15,23,42,.95);color:#fff}'
    '@media(max-width:600px){#introBack{left:14px;bottom:16px;padding:8px 12px;font-size:13px}}'
    '</style>'
    '<a id="introBack" href="/" target="_top" rel="noopener" '
    'title="返回 ITstudy 平台（按当前身份进入）">← 返回 ITstudy</a>'
)
_AI_TAG = f'<script src="{AI_SCRIPT}"></script>'
_SANDBOX_SHIM = r"""<script>/* __ITSTUDY_SANDBOX_SHIM__ */
(function () {
  if (window.__ITSTUDY_SANDBOX_SHIM__) return;
  window.__ITSTUDY_SANDBOX_SHIM__ = true;
  function makeStore() {
    var data = Object.create(null);
    return {
      getItem: function (k) { return Object.prototype.hasOwnProperty.call(data, k) ? data[k] : null; },
      setItem: function (k, v) { data[k] = String(v); },
      removeItem: function (k) { delete data[k]; },
      clear: function () { data = Object.create(null); },
      key: function (i) { var ks = Object.keys(data); return i >= 0 && i < ks.length ? ks[i] : null; },
      get length() { return Object.keys(data).length; }
    };
  }
  function ensure(name) {
    try { var probe = window[name]; probe.getItem("__itstudy_probe__"); return; } catch (e) {}
    var store = makeStore();
    try { Object.defineProperty(window, name, { configurable: true, enumerable: true, get: function () { return store; } }); }
    catch (e2) { try { window[name] = store; } catch (e3) {} }
  }
  ensure("localStorage"); ensure("sessionStorage");
})();
</script>"""
_COPYRIGHT_TEXT = (
    '© 2025-2026 YINJUN 版权所有 · 允许教学与个人学习使用 · '
    '商业用途请联系权利人 YINJUN（188878477@qq.com）获得授权')
_COPYRIGHT_FLOW = (
    '<!-- ITSTUDY_COPYRIGHT:begin -->'
    '<div id="itstudy-copyright" style="margin:24px auto 16px;max-width:960px;'
    'padding:10px 16px;border-top:1px solid rgba(148,163,184,.35);'
    'text-align:center;font:12px/1.6 -apple-system,BlinkMacSystemFont,'
    '"Segoe UI","Microsoft YaHei",sans-serif;color:#64748b;">'
    + _COPYRIGHT_TEXT + '</div>'
    '<!-- ITSTUDY_COPYRIGHT:end -->')
_COPYRIGHT_FIXED = (
    '<!-- ITSTUDY_COPYRIGHT:begin -->'
    '<div id="itstudy-copyright" style="position:fixed;left:50%;bottom:6px;'
    'transform:translateX(-50%);z-index:2147483000;pointer-events:none;'
    'white-space:nowrap;padding:3px 12px;border-radius:999px;'
    'background:rgba(15,23,42,.78);color:#e5e7eb;font:11px/1.5 '
    '-apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",'
    'sans-serif;box-shadow:0 2px 8px rgba(15,23,42,.25);">'
    + _COPYRIGHT_TEXT + '</div>'
    '<!-- ITSTUDY_COPYRIGHT:end -->')

_RANDOMUUID_POLYFILL = """<script>
/* ITSTUDY_RANDOMUUID_POLYFILL: 局域网 HTTP 非安全上下文没有 crypto.randomUUID */
(function () {
  var c = window.crypto || (window.crypto = {});
  if (typeof c.randomUUID === 'function') return;
  c.randomUUID = function () {
    var b = new Uint8Array(16);
    if (typeof c.getRandomValues === 'function') c.getRandomValues(b);
    else for (var i = 0; i < 16; i++) b[i] = Math.floor(Math.random() * 256);
    b[6] = (b[6] & 15) | 64;
    b[8] = (b[8] & 63) | 128;
    var s = '';
    for (var j = 0; j < 16; j++) s += (b[j] + 256).toString(16).slice(1);
    return s.slice(0, 8) + '-' + s.slice(8, 12) + '-' + s.slice(12, 16) +
      '-' + s.slice(16, 20) + '-' + s.slice(20);
  };
})();
</script>"""

_TEXT_EXTS = {'.html', '.htm', '.js', '.mjs', '.css', '.json'}
_TEXT_MIME = {
    '.js': 'application/javascript',
    '.mjs': 'application/javascript',
    '.css': 'text/css',
    '.json': 'application/json',
}

_transform_cache = {}
_transform_lock = threading.Lock()
_CACHE_MAX_ENTRIES = 32
_CACHE_MAX_BYTES = 2 * 1024 * 1024


def clear_transform_cache():
    with _transform_lock:
        _transform_cache.clear()


def _matches(rel_path, patterns):
    return any(fnmatch.fnmatch(rel_path, p) for p in (patterns or []))


def _expand(plugin, value):
    return ((value or '')
            .replace('{prefix}', plugin.url_prefix)
            .replace('{prefix_base}', plugin.url_prefix.rstrip('/')))


def _apply_rewrites(plugin, rel_path, text):
    for rewrite in plugin.path_prefix_rewrites:
        src = rewrite.get('from') or ''
        if src:
            text = text.replace(src, _expand(plugin, rewrite.get('to')))
    for rewrite in plugin.file_rewrites:
        if fnmatch.fnmatch(rel_path, rewrite.get('file') or ''):
            old = rewrite.get('old') or ''
            if old and old in text:
                text = text.replace(old, _expand(plugin, rewrite.get('new')))
    if _matches(rel_path, plugin.random_uuid_polyfill_files):
        if 'ITSTUDY_RANDOMUUID_POLYFILL' not in text:
            idx = text.lower().find('</head>')
            if idx < 0:
                text = _RANDOMUUID_POLYFILL + text
            else:
                text = text[:idx] + _RANDOMUUID_POLYFILL + text[idx:]
    return text


def _inject_assistant(text, fixed=False):
    """加载平台 AI 助手、返回入口，并注入 YINJUN 版权声明。"""
    extra = ''
    inject_tags = ''
    # 插件页面已用 CSP sandbox 隔离为 opaque origin，localStorage 会抛
    # SecurityError；注入内存态 Storage shim，保证插件渲染与状态可用。
    if '__ITSTUDY_SANDBOX_SHIM__' not in text:
        inject_tags += _SANDBOX_SHIM + '\n'
    if 'intro-ai.js' not in text:
        # AI 入口注入到 <head> 起始处同步执行：必须早于页面内联脚本
        # （离线 SPA 会覆盖 window.fetch，先执行才能保存原生 fetch）。
        inject_tags += _AI_TAG + '\n'
    if inject_tags:
        head = re.search(r'<head\b[^>]*>', text, re.IGNORECASE)
        if head:
            idx = head.end()
            text = text[:idx] + '\n' + inject_tags + text[idx:]
        else:
            text = inject_tags + text
    if 'introBack' not in text:
        extra += _BACK_LINK + '\n'
    if 'ITSTUDY_COPYRIGHT' not in text:
        extra += (_COPYRIGHT_FIXED if fixed else _COPYRIGHT_FLOW) + '\n'
    if not extra:
        return text
    idx = text.lower().rfind('</body>')
    if idx < 0:
        return text + '\n' + extra
    return text[:idx] + extra + text[idx:]

def _read_transformed(path, cache_tag, transform):
    stat = os.stat(path)
    key = (path, stat.st_mtime_ns, stat.st_size, cache_tag)
    with _transform_lock:
        if key in _transform_cache:
            return _transform_cache[key]
    with open(path, encoding='utf-8') as f:
        data = transform(f.read())
    if len(data) > _CACHE_MAX_BYTES:
        return data
    with _transform_lock:
        for old_key in [k for k in _transform_cache if k[0] == path and k != key]:
            _transform_cache.pop(old_key, None)
        _transform_cache[key] = data
        while len(_transform_cache) > _CACHE_MAX_ENTRIES:
            _transform_cache.pop(next(iter(_transform_cache)))
    return data


# ── 地理插件瓦片服务（离线缓存 + 白名单回源 + 占位图）──────────

def _make_png(w, h, rgb):
    raw = b''.join(b'\x00' + bytes(rgb) * w for _ in range(h))

    def chunk(tag, data):
        body = tag + data
        return (struct.pack('>I', len(data)) + body
                + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF))

    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9))
            + chunk(b'IEND', b''))


_PLACEHOLDER_PNG = _make_png(256, 256, (232, 234, 237))
_TILE_CTYPE = {
    '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png',
    '.webp': 'image/webp', '.gif': 'image/gif',
}
_tile_fetch_failed = {}
_tile_lock = threading.Lock()
_TILE_MAX_BYTES = 5 * 1024 * 1024   # 单张瓦片上限：拒绝超大响应拖垮内存
_TILE_FAILED_MAX = 512              # 失败缓存条数上限：防不同 URL 撑爆字典
_TILE_KEY_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """拒绝跟随 3xx 重定向：白名单域上的开放重定向可跳转内网/任意主机。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_tile_opener = urllib.request.build_opener(_NoRedirectHandler)


def _fnv(text):
    h = 0x811c9dc5
    for b in text.encode('utf-8'):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return '%08x' % h


def _host_ok(url, allowed_hosts):
    try:
        parts = urllib.parse.urlsplit(url)
        if (parts.scheme or '').lower() not in ('http', 'https'):
            return False
        host = (parts.hostname or '').lower()
    except ValueError:
        return False
    return any(host == h or host.endswith('.' + h) for h in allowed_hosts)


def _mark_tile_failed(key, now, retry_after):
    with _tile_lock:
        if len(_tile_fetch_failed) >= _TILE_FAILED_MAX:
            cutoff = now - retry_after
            for k in [k for k, v in _tile_fetch_failed.items() if v < cutoff]:
                _tile_fetch_failed.pop(k, None)
            if len(_tile_fetch_failed) >= _TILE_FAILED_MAX:
                _tile_fetch_failed.clear()
        _tile_fetch_failed[key] = now


def _fetch_tile(url, timeout, retry_after):
    now = time.time()
    key = _fnv(url)
    with _tile_lock:
        last = _tile_fetch_failed.get(key)
        if last and now - last < retry_after:
            return None, None
    try:
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                          'AppleWebKit/537.36 (KHTML, like Gecko) '
                          'Chrome/122.0 Safari/537.36',
            'Accept': 'image/avif,image/webp,image/png,image/*,*/*;q=0.8',
            'Referer': 'https://giser.cloud/',
        })
        with _tile_opener.open(req, timeout=timeout) as resp:
            ctype = (resp.headers.get('Content-Type') or '').split(';')[0].strip().lower()
            body = resp.read(_TILE_MAX_BYTES + 1)
    except Exception:
        _mark_tile_failed(key, now, retry_after)
        return None, None
    ext = {'image/png': '.png', 'image/jpeg': '.jpg', 'image/jpg': '.jpg',
           'image/webp': '.webp', 'image/gif': '.gif'}.get(ctype)
    if (not ext or len(body) < 64 or len(body) > _TILE_MAX_BYTES
            or body[:2] in (b'<', b'{', b'[')):
        _mark_tile_failed(key, now, retry_after)
        return None, None
    with _tile_lock:
        _tile_fetch_failed.pop(key, None)
    return body, ext


def _find_tile(cache_dir, key):
    if not key or not _TILE_KEY_RE.match(key) or not os.path.isdir(cache_dir):
        return None
    exact = os.path.join(cache_dir, key)
    if os.path.isfile(exact):
        return exact
    # 按已知瓦片扩展名直接探测，避免未命中时每请求 listdir 扫整个缓存目录
    for ext in _TILE_CTYPE:
        candidate = os.path.join(cache_dir, key + ext)
        if os.path.isfile(candidate):
            return candidate
    return None


def _save_tile(cache_dir, key, body, ext):
    try:
        os.makedirs(cache_dir, exist_ok=True)
        tmp = os.path.join(cache_dir, key + ext + '.part')
        with open(tmp, 'wb') as f:
            f.write(body)
        os.replace(tmp, os.path.join(cache_dir, key + ext))
    except OSError:
        pass


def _serve_tile(plugin, tail_path):
    cfg = plugin.tiles
    tail = [p for p in tail_path.split('/') if p]
    template = request.args.get('u')
    final = None
    key = ''
    if template and len(tail) >= 3:
        z, x, y = tail[0], tail[1], tail[2]
        final = template.replace('{z}', z).replace('{x}', x).replace('{y}', y)
        if '{-y}' in final:
            try:
                final = final.replace('{-y}', str((1 << int(z)) - 1 - int(y)))
            except ValueError:
                pass
        key = _fnv(final)
    elif tail:
        key = os.path.splitext(tail[-1])[0]

    cache_dir = os.path.join(plugin.directory, cfg['cache_dir'].rstrip('/'))
    hit = _find_tile(cache_dir, key) if key else None
    if hit:
        ext = os.path.splitext(hit)[1].lower()
        with open(hit, 'rb') as f:
            return Response(f.read(),
                            content_type=_TILE_CTYPE.get(ext, 'image/png'))
    if final and _host_ok(final, cfg.get('allowed_hosts') or []):
        body, ext = _fetch_tile(final, cfg.get('fetch_timeout', 6),
                                cfg.get('retry_after', 600))
        if body:
            if key:
                _save_tile(cache_dir, key, body, ext)
            return Response(body, content_type=_TILE_CTYPE.get(ext, 'image/png'))
    return Response(_PLACEHOLDER_PNG, content_type='image/png')


# ── 文件服务 ──────────────────────────────────────────────────

def _is_existing_file(path):
    if os.path.isdir(path):
        return os.path.isfile(os.path.join(path, 'index.html'))
    return os.path.isfile(path)


def resolve_plugin_rel(plugin, filename):
    clean = (filename or '').strip('/')
    if not clean:
        return plugin.entry
    if '\\' in clean or '..' in clean.split('/'):
        abort(404)
    if plugin.spa_exact or plugin.spa_prefixes:
        if clean in (plugin.spa_exact or set()) or any(
                clean.startswith(p) for p in plugin.spa_prefixes or []):
            return plugin.spa_entry or plugin.entry
    if plugin.tiles:
        tile_prefix = (plugin.tiles.get('path_prefix') or '').strip('/')
        if tile_prefix and (clean == tile_prefix
                            or clean.startswith(tile_prefix + '/')):
            return clean
    target = os.path.join(plugin.directory, *clean.split('/'))
    if plugin.spa_fallbacks and not os.path.splitext(clean)[1]:
        for fallback in plugin.spa_fallbacks:
            prefix = (fallback.get('prefix') or '').strip('/')
            if prefix and (clean == prefix or clean.startswith(prefix + '/')):
                if not _is_existing_file(target):
                    return (fallback.get('shell') or plugin.entry).strip('/')
    if os.path.isdir(target):
        return clean.rstrip('/') + '/index.html'
    return clean


def serve_plugin_file(plugin, rel_path):
    if (not rel_path or rel_path.startswith('/') or '\\' in rel_path
            or '..' in rel_path.split('/')):
        abort(404)
    if plugin.tiles:
        tile_prefix = (plugin.tiles.get('path_prefix') or '').strip('/')
        if tile_prefix and (rel_path == tile_prefix
                            or rel_path.startswith(tile_prefix + '/')):
            tail = rel_path[len(tile_prefix):].lstrip('/')
            return _serve_tile(plugin, tail)

    full_path = os.path.join(plugin.directory, *rel_path.split('/'))
    if not os.path.isfile(full_path):
        abort(404)
    ext = os.path.splitext(rel_path)[1].lower()
    if ext in ('.html', '.htm'):
        fixed = _matches(rel_path, plugin.fixed_overlay_files)

        def transform_html(text):
            return _inject_assistant(
                _apply_rewrites(plugin, rel_path, text), fixed=fixed)

        data = _read_transformed(full_path, f'html:{plugin.id}:{fixed}',
                                 transform_html)
        resp = Response(data, content_type='text/html; charset=utf-8')
        resp.headers['Cache-Control'] = 'no-cache'
        return resp
    rewrite_globs = [r.get('file') for r in plugin.file_rewrites]
    if ext in _TEXT_EXTS and (plugin.path_prefix_rewrites
                              or _matches(rel_path, rewrite_globs)):
        data = _read_transformed(
            full_path, f'text:{plugin.id}',
            lambda text: _apply_rewrites(plugin, rel_path, text))
        mime = _TEXT_MIME.get(ext, 'text/plain')
        resp = Response(data, content_type=f'{mime}; charset=utf-8')
        resp.headers['Cache-Control'] = 'private, max-age=600'
        return resp
    return send_from_directory(plugin.directory, rel_path,
                               conditional=True, max_age=3600)


def serve_plugin_site(plugin, filename=''):
    require_plugin_access(plugin)
    rel_path = resolve_plugin_rel(plugin, filename)
    return serve_plugin_file(plugin, rel_path)


def serve_plugin_alias(plugin, alias, filename=''):
    require_plugin_access(plugin)
    clean = (filename or '').strip('/')
    if '\\' in clean or '..' in clean.split('/'):
        abort(404)
    base_dir = (alias.get('dir') or '').strip('/')
    rel_path = f'{base_dir}/{clean}'.strip('/') if base_dir else clean
    if not alias.get('allow_html', True) and rel_path.lower().endswith(
            ('.html', '.htm')):
        abort(404)
    return serve_plugin_file(plugin, rel_path)
