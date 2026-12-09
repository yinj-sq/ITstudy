# -*- coding: utf-8 -*-
"""初识化学 · 内置教学子网站（离线）。

资源目录：项目根 ``Introduction-Chemistry/``（随安装包分发，不入 git）。
访问入口：``/chem-intro/``，仅管理员、被授权的教师及对应班级学生可用。

授权复用平台既有的「内置资源 + 年级×学科」机制：
``Resource.builtin_key='chem_intro'`` + ``resource_audience``。管理员在
「资源管理 → 内置资源批量授权」中按学科授权后，教师在编辑/只读模式都能
在课堂中使用；学生跟随被授权教师（课堂大屏指定班级）获得访问范围。

子站的 3D 单页（content/lab3d）原本按站点根目录部署，这里在响应期做两个
最小改写，使其能在 ``/chem-intro/`` 前缀下工作：
- index-offline.html 的路径前缀剥离脚本保留 ``/chem-intro``；
- React Router 入口注入 ``basename='/chem-intro'``。
"""
import json
import os
import uuid

from flask import (Blueprint, Response, abort, send_from_directory, session)

from app.decorators import authenticated_required

chem_intro_bp = Blueprint('chem_intro', __name__, url_prefix='')

CHEM_INTRO_URL = '/chem-intro/'
CHEM_INTRO_KEY = 'chem_intro'
CHEM_INTRO_TITLE = '初识化学'
CHEM_INTRO_SUBJECT = '化学'
CHEM_INTRO_DIR_NAME = 'Introduction-Chemistry'

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_CHEM_INTRO_DIR = os.path.join(_BASE, CHEM_INTRO_DIR_NAME)

_SPA_ENTRY = 'content/lab3d/index-offline.html'
_SPA_EXACT = ('experiments', 'experiment', 'admin', 'account', 'privacy')
_ROUTER_BUNDLE = 'content/lab3d/assets/index-CCp-HNtK.js'

# 响应期改写缓存：(路径, mtime_ns, size) -> 文本；大文件不缓存，避免
# 几百个 PhET 页面各占数 MB 内存。
_transform_cache = {}
_CACHE_MAX_ENTRIES = 32
_CACHE_MAX_BYTES = 2 * 1024 * 1024
_AI_TAG = '<script src="/static/js/chem-intro-ai.js" defer></script>'
_BACK_LINK = (
    '<style>#chemIntroBack{position:fixed;left:20px;bottom:20px;z-index:9997;'
    'display:inline-flex;align-items:center;gap:6px;padding:9px 15px;'
    'border-radius:999px;background:rgba(15,23,42,.82);color:#fff;'
    'font:600 14px/1.2 -apple-system,BlinkMacSystemFont,"Segoe UI",'
    '"Microsoft YaHei",sans-serif;text-decoration:none;'
    'box-shadow:0 6px 18px rgba(15,23,42,.35);border:1px solid rgba(255,255,255,.28);'
    'backdrop-filter:blur(8px)}#chemIntroBack:hover{background:rgba(15,23,42,.95);color:#fff}'
    '@media(max-width:600px){#chemIntroBack{left:14px;bottom:16px;padding:8px 12px;font-size:13px}}'
    '</style>'
    '<a id="chemIntroBack" href="/" target="_top" rel="noopener" '
    'title="返回 ITstudy 平台（按当前身份进入）">← 返回 ITstudy</a>'
)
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


# ── 内置资源种子 ──────────────────────────────────────────────

def _suppressed(key):
    from app.models import SystemConfig
    return SystemConfig.get(f'builtin_suppressed:{key}') == '1'


def _default_lesson_tree():
    return [{
        'id': uuid.uuid4().hex[:12], 'title': CHEM_INTRO_TITLE,
        'type': 'section', 'children': [], 'items': [{
            'id': uuid.uuid4().hex[:12], 'title': '初识化学 · 离线学习站',
            'kind': 'link', 'src': CHEM_INTRO_URL,
            'visible': {'teacher': True, 'student': True},
        }],
    }]


def ensure_chem_intro_resource():
    """幂等创建/修复初识化学的内置资源行。

    与化学仿真不同，这里不写入通配授权：资源默认只有管理员可见，必须由
    管理员在「内置资源批量授权」中按年级×学科显式开放给教师。
    """
    from app.extensions import db
    from app.models import Resource, Subject
    from app.utils import invalidate_lookup_cache

    if _suppressed(CHEM_INTRO_KEY):
        return 0
    row = Resource.query.filter_by(builtin_key=CHEM_INTRO_KEY).order_by(
        Resource.id).first()
    subject = None
    if row is not None and row.subject_id:
        subject = db.session.get(Subject, row.subject_id)
    if subject is None:
        subject = Subject.query.filter_by(name=CHEM_INTRO_SUBJECT).first()
    subject_created = subject is None
    if subject_created:
        max_order = db.session.query(db.func.max(Subject.sort_order)).scalar() or 0
        subject = Subject(name=CHEM_INTRO_SUBJECT, sort_order=max_order + 1)
        db.session.add(subject)
        db.session.flush()

    changed = int(subject_created)
    if row is None:
        row = Resource(
            title=CHEM_INTRO_TITLE, url=CHEM_INTRO_URL, subject_id=subject.id,
            creator_type='admin', creator_name='系统内置',
            is_builtin=True, builtin_key=CHEM_INTRO_KEY, is_public=False,
            show_in_student=True, show_in_classroom=True, quiz_mode='none',
            lesson_tree=json.dumps(_default_lesson_tree(),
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
            row.lesson_tree = json.dumps(_default_lesson_tree(),
                                         ensure_ascii=False)
            changed += 1
    db.session.commit()
    if subject_created:
        invalidate_lookup_cache('subjects')
    if changed:
        from app.blueprints.resources import _invalidate_study_caches
        _invalidate_study_caches()
    return changed


# ── 访问控制 ──────────────────────────────────────────────────

def _builtin_resource():
    from app.models import Resource
    return Resource.query.filter_by(
        builtin_key=CHEM_INTRO_KEY, is_builtin=True).order_by(
            Resource.id).first()


def _require_access():
    """管理员、被授权教师、被授权教师的班级学生放行；其余 403。"""
    if session.get('is_admin'):
        return
    res = _builtin_resource()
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


# ── 文件服务 ──────────────────────────────────────────────────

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


def _transform_lab3d_html(text):
    """让 3D 单页的 BrowserRouter 保持在 /chem-intro 前缀下。"""
    text = text.replace(
        "var marker = '/content/lab3d';",
        "var marker = '/chem-intro/content/lab3d';")
    text = text.replace(
        "history.replaceState(null, '', target);",
        "history.replaceState(null, '', '/chem-intro' + target);")
    if 'ITSTUDY_RANDOMUUID_POLYFILL' not in text:
        idx = text.lower().find('</head>')
        if idx < 0:
            text = _RANDOMUUID_POLYFILL + text
        else:
            text = text[:idx] + _RANDOMUUID_POLYFILL + text[idx:]
    return text


def _transform_lab3d_bundle(text):
    """给 React Router 入口补 basename（否则前缀路径匹配不到路由）。"""
    old = 'f.jsx(Ay,{children:f.jsx(jr,{})})'
    new = 'f.jsx(Ay,{basename:"/chem-intro",children:f.jsx(jr,{})})'
    return text.replace(old, new)


def _read_transformed(path, transform):
    stat = os.stat(path)
    key = (path, stat.st_mtime_ns, stat.st_size)
    if key in _transform_cache:
        return _transform_cache[key]
    with open(path, encoding='utf-8') as f:
        data = transform(f.read())
    if len(data) > _CACHE_MAX_BYTES:
        return data
    # 资源更新后旧键不再命中，顺手清掉同路径旧版本，避免缓存无限增长
    for old_key in [k for k in _transform_cache if k[0] == path]:
        if old_key != key:
            _transform_cache.pop(old_key, None)
    _transform_cache[key] = data
    while len(_transform_cache) > _CACHE_MAX_ENTRIES:
        _transform_cache.pop(next(iter(_transform_cache)))
    return data


def _inject_ai_assistant(text, fixed=False):
    """加载平台 AI 助手、返回入口，并注入 YINJUN 版权声明。"""
    extra = ''
    if 'chem-intro-ai.js' not in text:
        extra += _AI_TAG + '\n'
    if 'chemIntroBack' not in text:
        extra += _BACK_LINK + '\n'
    if 'ITSTUDY_COPYRIGHT' not in text:
        extra += (_COPYRIGHT_FIXED if fixed else _COPYRIGHT_FLOW) + '\n'
    if not extra:
        return text
    idx = text.lower().rfind('</body>')
    if idx < 0:
        return text + '\n' + extra
    return text[:idx] + extra + text[idx:]


def _serve_rel(rel_path):
    """按相对路径发送子站文件；HTML/入口 JS 做必要改写。"""
    if (not rel_path or rel_path.startswith('/') or '\\' in rel_path
            or '..' in rel_path.split('/')):
        abort(404)
    path = os.path.join(_CHEM_INTRO_DIR, *rel_path.split('/'))
    if not os.path.isfile(path):
        abort(404)
    if rel_path == _SPA_ENTRY:
        data = _read_transformed(
            path, lambda text: _inject_ai_assistant(
                _transform_lab3d_html(text), fixed=True))
        resp = Response(data, content_type='text/html; charset=utf-8')
        resp.headers['Cache-Control'] = 'no-cache'
        return resp
    if rel_path == _ROUTER_BUNDLE:
        data = _read_transformed(path, _transform_lab3d_bundle)
        resp = Response(data, content_type='application/javascript; charset=utf-8')
        resp.headers['Cache-Control'] = 'private, max-age=600'
        return resp
    ext = os.path.splitext(rel_path)[1].lower()
    if ext in ('.html', '.htm'):
        data = _read_transformed(path, _inject_ai_assistant)
        resp = Response(data, content_type='text/html; charset=utf-8')
        resp.headers['Cache-Control'] = 'no-cache'
        return resp
    resp = send_from_directory(
        _CHEM_INTRO_DIR, rel_path, conditional=True, max_age=3600)
    return resp


def _resolve_rel(filename):
    clean = (filename or '').strip('/')
    if not clean:
        return 'index.html'
    if clean in _SPA_EXACT or clean.startswith('experiment/'):
        return _SPA_ENTRY
    path = os.path.join(_CHEM_INTRO_DIR, *clean.split('/'))
    if os.path.isdir(path):
        return clean.rstrip('/') + '/index.html'
    return clean


# ── 路由 ──────────────────────────────────────────────────────

@chem_intro_bp.route('/chem-intro/', defaults={'filename': ''})
@chem_intro_bp.route('/chem-intro/<path:filename>')
@authenticated_required
def chem_intro_site(filename=''):
    _require_access()
    return _serve_rel(_resolve_rel(filename))


@chem_intro_bp.route('/content/lab3d/<path:filename>')
@authenticated_required
def chem_intro_lab3d_asset(filename):
    """3D 单页以 /content/lab3d/... 根绝对路径取资源，这里按前缀路由映射。

    只映射静态资源；HTML 入口统一走 /chem-intro/，避免 SPA 路由脱离前缀。
    """
    _require_access()
    if filename.lower().endswith(('.html', '.htm')):
        abort(404)
    return _serve_rel('content/lab3d/' + filename)


@chem_intro_bp.route('/assets/<path:filename>')
@authenticated_required
def chem_intro_lab3d_assets(filename):
    """3D 单页动态 import 使用站点根 /assets/ 路径（原离线服务器行为）。"""
    _require_access()
    return _serve_rel('content/lab3d/assets/' + filename)


@chem_intro_bp.route('/previews/<path:filename>')
@authenticated_required
def chem_intro_lab3d_previews(filename):
    """3D 单页预览图使用站点根 /previews/ 路径。"""
    _require_access()
    return _serve_rel('content/lab3d/previews/' + filename)


@chem_intro_bp.route('/geography/<path:filename>')
@authenticated_required
def chem_intro_lab3d_geography(filename):
    """3D 单页地理实验贴图使用站点根 /geography/ 路径。"""
    _require_access()
    return _serve_rel('content/lab3d/geography/' + filename)
