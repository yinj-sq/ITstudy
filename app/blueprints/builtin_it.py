# -*- coding: utf-8 -*-
"""内置信息科技资源：目录 ``1/`` 下三套 Python 教学资源。

- 首次启动把 ``1/<目录>`` 复制到 ``static/uploads/<目录>``（安装包会直接
  把三套目录预置到 uploads，复制仅用于开发环境/缺文件兜底）。
- 以 ``builtin_key`` 幂等创建内置 Resource，并给“信息科技”学科授权；
  教师编辑/只读模式均可课堂使用，学生跟随任课教师范围。
- 对每个 HTML 文件注入测验采集器（实际 Resource ID），成绩进入
  ``resource_quiz_result`` 供管理端可视化分析。
"""
import json
import logging
import os
import re
import shutil
import uuid

from app.extensions import db
from app.models import Resource, Subject, resource_audience
from app.utils import inject_quiz_collector, is_html_injected

_BASE = os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))
_log = logging.getLogger(__name__)

IT_SUBJECT_NAME = '信息科技'

# 与 tools/add_builtin_copyright.py 保持一致；已安装环境启动时按此文案
# 更新 static/uploads 中三套 Python 资源的版权声明（含联系方式）。
COPYRIGHT_TEXT = (
    '© 2025-2026 YINJUN 版权所有 · 允许教学与个人学习使用 · '
    '商业用途请联系权利人 YINJUN（188878477@qq.com）获得授权')
_COPYRIGHT_BLOCK_RE = re.compile(
    r'<!--\s*ITSTUDY_COPYRIGHT:begin\s*-->.*?'
    r'<!--\s*ITSTUDY_COPYRIGHT:end\s*-->',
    re.IGNORECASE | re.DOTALL)


def _copyright_block():
    style = ('margin:24px auto 16px;max-width:960px;padding:10px 16px;'
             'border-top:1px solid rgba(148,163,184,.35);text-align:center;'
             "font:12px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',"
             "'Microsoft YaHei',sans-serif;color:#64748b;")
    return ('<!-- ITSTUDY_COPYRIGHT:begin -->\n'
            f'<div id="itstudy-copyright" style="{style}">'
            f'{COPYRIGHT_TEXT}</div>\n'
            '<!-- ITSTUDY_COPYRIGHT:end -->')


def _refresh_copyright(fp):
    """升级环境同步版权文案：缺声明则补，旧文案则替换；内容未变不写盘。"""
    try:
        with open(fp, encoding='utf-8', errors='ignore') as f:
            text = f.read()
    except OSError:
        return False
    block = _copyright_block()
    if COPYRIGHT_TEXT in text:
        return False
    if 'ITSTUDY_COPYRIGHT' in text:
        new_text = _COPYRIGHT_BLOCK_RE.sub(lambda _m: block, text, count=1)
    else:
        idx = text.lower().rfind('</body>')
        if idx < 0:
            new_text = text.rstrip() + '\n' + block + '\n'
        else:
            new_text = text[:idx] + block + '\n' + text[idx:]
    if new_text == text:
        return False
    try:
        with open(fp, 'w', encoding='utf-8') as f:
            f.write(new_text)
        return True
    except OSError:
        _log.warning('更新版权声明失败: %s', fp, exc_info=True)
        return False

# key, 资源标题, 源目录名, 入口文件
BUILTIN_IT_RESOURCES = (
    ('it_python_basic', 'Python 基础', 'python基础', 'index.html'),
    ('it_python_crawler', 'Python 进阶之爬虫', 'Python进阶之爬虫',
     'Python爬虫系统学习.html'),
    ('it_python_ai', 'Python 进阶之大数据与人工智能',
     'Python进阶之大数据与人工智能', '大数据与人工智能系统学习.html'),
    ('it_flow_topology', '流程拓扑图画板 V4.0', '流程拓扑图画板V4.0',
     'index.html'),
)


def _suppressed(key):
    from app.models import SystemConfig
    return SystemConfig.get(f'builtin_suppressed:{key}') == '1'


def _source_dir(name):
    return os.path.join(_BASE, '1', name)


def _target_dir(name):
    return os.path.join(_BASE, 'static', 'uploads', name)


def _ensure_target_dir(name):
    target = _target_dir(name)
    if os.path.isdir(target):
        return True
    source = _source_dir(name)
    if not os.path.isdir(source):
        return False
    os.makedirs(os.path.dirname(target), exist_ok=True)
    shutil.copytree(
        source, target,
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc', '.DS_Store'))
    return True


def _html_files(dir_name):
    root = _target_dir(dir_name)
    out = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
        for fn in sorted(files):
            if not fn.lower().endswith(('.html', '.htm')):
                continue
            if fn.endswith('.bak'):
                continue
            rel = os.path.relpath(os.path.join(folder, fn), root)
            out.append(rel.replace('\\', '/'))
    return out


def _all_files(dir_name):
    root = _target_dir(dir_name)
    out = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.'))
        for fn in sorted(files):
            if fn.endswith('.bak') or fn.startswith('.'):
                continue
            rel = os.path.relpath(os.path.join(folder, fn), root)
            out.append(rel.replace('\\', '/'))
    return out


def _lesson_title(rel):
    stem = os.path.splitext(rel)[0].replace('\\', '/').split('/')[-1]
    return '课程首页' if stem.lower() == 'index' else stem


def _lesson_tree(title, dir_name, entry):
    """只暴露主页；其余页面由主页内链接进入（课堂同样如此）。"""
    return [{
        'id': uuid.uuid4().hex[:12], 'title': title, 'type': 'section',
        'children': [], 'items': [{
            'id': uuid.uuid4().hex[:12],
            'title': _lesson_title(entry),
            'kind': 'link',
            'src': f'/static/uploads/{dir_name}/{entry}',
            'visible': {'teacher': True, 'student': True},
        }],
    }]


def _file_permissions(files, entry):
    """文件列表只展示主页；子页面/素材仍可由主页链接在课堂内读取。"""
    return json.dumps({
        rel: {'show': False, 'download': True}
        for rel in files if rel != entry
    }, ensure_ascii=False)


def _ensure_subject():
    subject = Subject.query.filter_by(name=IT_SUBJECT_NAME).first()
    if subject is not None:
        return subject, False
    old = Subject.query.filter_by(name='高中信息科技').first()
    if old is not None:
        old.name = IT_SUBJECT_NAME
        return old, True
    max_order = db.session.query(db.func.max(Subject.sort_order)).scalar() or 0
    subject = Subject(name=IT_SUBJECT_NAME, sort_order=max_order + 1)
    db.session.add(subject)
    db.session.flush()
    return subject, True


def ensure_builtin_it_resources():
    """幂等创建/修复三套内置资源并完成采集注入。"""
    subject, subject_changed = _ensure_subject()
    changed = int(subject_changed)
    for key, title, dir_name, entry in BUILTIN_IT_RESOURCES:
        if _suppressed(key):
            continue
        if not _ensure_target_dir(dir_name):
            continue
        files = _html_files(dir_name)
        if not files:
            continue
        if entry not in files:
            entry = files[0]
        all_files = _all_files(dir_name)
        url = f'/static/uploads/{dir_name}/{entry}'

        row = Resource.query.filter_by(builtin_key=key).order_by(
            Resource.id).first()
        if row is None:
            row = Resource(
                title=title, url=url, subject_id=subject.id,
                creator_type='admin', creator_name='系统内置',
                is_builtin=True, builtin_key=key, is_public=False,
                show_in_student=True, show_in_classroom=True,
                quiz_mode='inject', allow_related_files=True,
                file_permissions=_file_permissions(all_files, entry),
                lesson_tree=json.dumps(
                    _lesson_tree(title, dir_name, entry),
                    ensure_ascii=False))
            db.session.add(row)
            db.session.flush()
            changed += 1
        else:
            if not row.is_builtin:
                row.is_builtin = True
                changed += 1
            if row.subject_id is None:
                row.subject_id = subject.id
                changed += 1
            if row.quiz_mode != 'inject':
                row.quiz_mode = 'inject'
                changed += 1
            if not row.allow_related_files:
                row.allow_related_files = True
                changed += 1
            new_tree = json.dumps(
                _lesson_tree(title, dir_name, entry), ensure_ascii=False)
            if row.lesson_tree != new_tree:
                row.lesson_tree = new_tree
                changed += 1
            new_perms = _file_permissions(all_files, entry)
            if row.file_permissions != new_perms:
                row.file_permissions = new_perms
                changed += 1

        has_audience = db.session.execute(
            resource_audience.select().where(
                resource_audience.c.resource_id == row.id)).first()
        if not has_audience:
            db.session.execute(resource_audience.insert().values(
                resource_id=row.id, grade=None, subject_id=subject.id))
            changed += 1

        injected = 0
        for rel in files:
            fp = os.path.join(_target_dir(dir_name), *rel.split('/'))
            try:
                if inject_quiz_collector(fp, row.id, rel) or is_html_injected(fp):
                    injected += 1
            except Exception:
                _log.warning('内置资源采集注入失败: %s', fp, exc_info=True)
            # 三套 Python 资源统一版权文案（含联系方式）；流程图画板不在此列
            if key != 'it_flow_topology':
                _refresh_copyright(fp)
        if injected and not row.injected:
            row.injected = True
            changed += 1
        row.quiz_inject_state = 'verified'
        row.quiz_pending_files = '[]'

    db.session.commit()
    if changed:
        from app.blueprints.resources import _invalidate_study_caches
        from app.utils import invalidate_lookup_cache
        _invalidate_study_caches()
        invalidate_lookup_cache('subjects')
    return changed
