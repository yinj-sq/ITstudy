# -*- coding: utf-8 -*-
"""管理员“管理总览”：首次部署检查、首用步骤与关键指标。"""
import os
import shutil
from datetime import datetime, timedelta

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, session, url_for)

from app.decorators import admin_login_required
from app.extensions import db
from app.models import (AIConfig, AccountSession, Class, ClassSchedule,
                        ClassroomSession, Log, Resource, Student, Subject,
                        Teacher, TeachingSession)
from app.utils import is_default_admin_account, parse_int

admin_dashboard_bp = Blueprint('admin_dashboard', __name__, url_prefix='')

_STATIC_CHECKS = (
    ('化学仿真', 'chem-lab/ketcher/index.html'),
    ('硬件仿真', 'hardware-sim/mmake/index.html'),
    ('ESP32-S3 仿真', 'hardware-sim/esp32-s3/index.html'),
    ('GeoGebra 离线包', 'geogebra/GeoGebra/deployggb.js'),
)


@admin_dashboard_bp.route('/admin/dashboard')
@admin_login_required
def admin_dashboard():
    base_dir = os.path.dirname(current_app.root_path)
    static_dir = current_app.static_folder
    now = datetime.now()

    classes = Class.query.count()
    subjects = Subject.query.count()
    teachers = Teacher.query.count()
    students = Student.query.count()
    resources = Resource.query.count()
    class_schedules = ClassSchedule.query.count()
    active_sessions = ClassroomSession.query.filter_by(is_active=True).count()
    teaching_active = TeachingSession.query.filter(
        TeachingSession.end_time.is_(None)).count()

    missing_static = [label for label, rel in _STATIC_CHECKS
                      if not os.path.isfile(os.path.join(static_dir, rel))]
    has_precompressed = os.path.isfile(
        os.path.join(static_dir, 'js', 'ai-chat.js.gz'))
    try:
        disk = shutil.disk_usage(base_dir)
        free_pct = disk.free / disk.total * 100
    except Exception:
        free_pct = None
    proxy_enabled = bool(current_app.config.get('TRUST_PROXY_HEADERS'))
    proxy_secret = bool(current_app.config.get('PROXY_SECRET'))
    proxy_trusted = request.environ.get('itstudy.trusted_proxy', True)
    proxy_ok = proxy_enabled and (not proxy_secret or proxy_trusted)
    ai_config = AIConfig.query.first()
    ai_enabled = bool(ai_config and ai_config.enabled)
    default_password = is_default_admin_account()
    active_terminals = AccountSession.query.filter(
        AccountSession.logout_at.is_(None),
        AccountSession.last_seen_at >= now - timedelta(minutes=10)).count()
    today_start = datetime(now.year, now.month, now.day)
    today_logins = AccountSession.query.filter(
        AccountSession.login_at >= today_start).count()

    def item(key, label, status, detail, url='', action=''):
        return {'key': key, 'label': label, 'status': status,
                'detail': detail, 'url': url, 'action': action}

    checks = [
        item('class', '账号与班级',
             'ok' if classes else 'warn',
             (f'已建 {classes} 个班级；学生可在「学生信息」用 Excel 批量导入'
              if classes else
              '还没有班级：先建班，再在「学生信息」下载模板批量导入学生'),
             '/admin/classes', '去建班'),
        item('subjects', '学科设置',
             'ok' if subjects else 'warn',
             (f'已配置 {subjects} 个学科' if subjects else
              '还没有学科；教师账号必须选择学科，请先在「资源管理」添加'),
             '/admin/resources', '去添加'),
        item('teachers', '教师账号',
             'ok' if teachers else 'warn',
             (f'已有 {teachers} 个教师账号' if teachers else
              '还没有教师账号；创建时需分配学科、年级和任课班级'
              '（需先完成上面的「学科设置」）'),
             '/admin/teacher_account', '去创建'),
        item('students', '学生账号',
             'ok' if students else 'warn',
             (f'已导入 {students} 名学生' if students else
              '还没有学生账号；可在「学生信息」用 Excel/文本批量导入'
              '（模板：学号/姓名/班级/年级）'),
             '/admin/students', '去导入'),
        item('resources', '教学资源',
             'ok' if resources else 'warn',
             f'已有 {resources} 个资源' if resources else '还没有上传教学资源',
             '/admin/resources/upload_page', '上传资源'),
        item('schedule', '课程表',
             'ok' if class_schedules else 'manual',
             (f'已配置 {class_schedules} 条课程安排' if class_schedules else
              '可选：管理员可统一配置，教师也可在「作息/课表」添加本人班级；'
              '未配置时仍可手动开启课堂'),
             '/admin/class_schedule', '去配置'),
        item('static', '仿真/离线产物',
             'ok' if not missing_static else 'warn',
             '化学、硬件、ESP32-S3、GeoGebra 资源齐全' if not missing_static
             else '缺少：' + '、'.join(missing_static),
             '/admin/system', '检查部署'),
        item('precompress', '静态预压缩',
             'ok' if has_precompressed else 'warn',
             '检测到 .gz 预压缩产物' if has_precompressed
             else '未检测到预压缩产物，可运行 tools/precompress_static.py',
             '/admin/system', '查看说明'),
        item('proxy', '登录 IP 归因',
             'ok' if proxy_ok else 'warn',
             ('已信任反向代理头（X-Real-IP / X-Forwarded-For）'
              if proxy_ok else
              '未启用 TRUST_PROXY_HEADERS；经 Nginx 部署时审计 IP 可能为代理地址'
              if not proxy_enabled else
              '已启用 TRUST_PROXY_HEADERS，但当前请求未携带正确的 '
              'X-Proxy-Secret；请检查 Nginx 的 proxy_set_header X-Proxy-Secret，'
              '否则账号轨迹会记录 127.0.0.1'),
             '/admin/account-trail', '查看轨迹'),
        item('password', '管理员口令',
             'warn' if default_password else 'ok',
             '仍为默认 admin/admin123，请立即修改' if default_password
             else '已使用非默认管理员口令',
             '/admin/accounts', '修改口令'),
        item('disk', '磁盘空间',
             'ok' if free_pct is None or free_pct >= 10 else 'warn',
             '无法读取磁盘' if free_pct is None
             else f'剩余 {free_pct:.0f}%（{disk.free / (1024**3):.1f} GB）',
             '/admin/backup', '备份'),
        item('backup', '数据备份', 'manual',
             '建议定期下载数据库备份并另行备份上传文件目录（或使用定时备份脚本）',
             '/admin/backup', '去备份'),
        item('time', '服务器时间', 'manual',
             f'当前 {now:%Y-%m-%d %H:%M:%S}；请确认系统时间同步（NTP）',
             '', ''),
        item('ai', 'AI 助手', 'ok' if ai_enabled else 'manual',
             '已启用' if ai_enabled else '未启用（可选）',
             '/admin/ai_config', '去配置'),
    ]

    steps = [
        {'label': '建班级', 'done': classes > 0,
         'url': '/admin/classes', 'detail': f'{classes} 个班级'},
        {'label': '添加学科', 'done': subjects > 0,
         'url': '/admin/resources',
         'detail': '教师账号必须归属学科；在「资源管理 → 学科管理」添加'},
        {'label': '建教师账号', 'done': teachers > 0,
         'url': '/admin/teacher_account',
         'detail': '分配学科、年级和任课班级'},
        {'label': '导入学生', 'done': students > 0,
         'url': '/admin/students',
         'detail': f'{students} 名学生；支持 Excel/文本批量导入'},
        {'label': '上传资源', 'done': resources > 0,
         'url': '/admin/resources/upload_page', 'detail': f'{resources} 个资源'},
        {'label': '配置课程表（可选）', 'done': class_schedules > 0,
         'optional': True, 'url': '/admin/class_schedule',
         'detail': '管理员统一配置，或教师在「作息/课表」添加本人班级；'
                   '未配置也可手动开课堂'},
        {'label': '开始课堂', 'done': active_sessions > 0 or teaching_active > 0,
         'url': '/admin/classroom',
         'detail': f'{active_sessions} 个班级大屏开启'},
    ]

    return render_template(
        'admin_dashboard.html', now=now, checks=checks, steps=steps,
        classes=classes, subjects=subjects, students=students,
        resources=resources,
        active_sessions=active_sessions, active_terminals=active_terminals,
        today_logins=today_logins, missing_static=missing_static,
        free_pct=free_pct, ai_enabled=ai_enabled)


def _health_dir_stats(path, cache_ttl=60):
    """目录占用统计（文件数/字节数），缓存 60s 避免每次刷新全盘遍历。"""
    from app.extensions import cache
    key = f'health:dir:{path}'
    cached = cache.get(key)
    if cached is not None:
        return cached
    total = 0
    count = 0
    if os.path.isdir(path):
        for root, _dirs, files in os.walk(path):
            for fn in files:
                try:
                    st = os.stat(os.path.join(root, fn))
                    total += st.st_size
                    count += 1
                except OSError:
                    pass
    data = {'bytes': total, 'files': count}
    try:
        cache.set(key, data, timeout=cache_ttl)
    except Exception:
        pass
    return data


@admin_dashboard_bp.route('/admin/health')
@admin_login_required
def admin_health():
    """系统健康页：数据库、磁盘、目录占用与在线运行概况。"""
    from datetime import datetime as _dt
    from sqlalchemy import or_ as _or_, text as _text
    from app.extensions import db as _db
    base_dir = os.path.dirname(current_app.root_path)
    now = _dt.now()

    db_info = {'ok': False, 'size_bytes': None, 'version': '', 'error': ''}
    try:
        row = _db.session.execute(_text(
            'SELECT pg_database_size(current_database()), version()')).first()
        if row:
            db_info = {
                'ok': True,
                'size_bytes': int(row[0] or 0),
                'version': str(row[1] or '').split(',')[0][:80],
                'error': '',
            }
    except Exception as exc:  # noqa: BLE001
        _db.session.rollback()
        db_info['error'] = str(exc)[:200]

    try:
        usage = shutil.disk_usage(base_dir)
        disk = {
            'total': usage.total, 'used': usage.used, 'free': usage.free,
            'percent': round(usage.used / usage.total * 100, 1) if usage.total else 0,
            'error': '',
        }
    except Exception:
        disk = {'total': 0, 'used': 0, 'free': 0, 'percent': 0,
                'error': '无法读取磁盘信息'}

    dir_rows = []
    for label, rel in (
        ('学习资源上传', 'static/uploads'),
        ('作业附件', 'static/homework'),
        ('学生提交', 'static/submissions'),
        ('题目图片', 'static/question_img'),
        ('分块临时区', 'static/chunks'),
        ('日志', 'logs'),
        ('数据/缓存', 'data'),
        ('实例配置', 'instance'),
        ('插件目录', 'Introduction'),
    ):
        st = _health_dir_stats(os.path.join(base_dir, rel))
        dir_rows.append({'label': label, 'rel': rel,
                         'bytes': st['bytes'], 'files': st['files']})

    cutoff = now - timedelta(minutes=30)
    online_students = Student.query.filter(_or_(
        Student.last_seen >= cutoff, Student.login_time >= cutoff)).count()
    counts = {
        'students': Student.query.count(),
        'teachers': Teacher.query.count(),
        'classes': Class.query.count(),
        'online_students': online_students,
        'active_classrooms': ClassroomSession.query.filter_by(
            is_active=True).count(),
        'active_terminals': AccountSession.query.filter(
            AccountSession.logout_at.is_(None),
            AccountSession.last_seen_at >= now - timedelta(minutes=10)).count(),
    }
    runtime = {
        'waitress_threads': current_app.config.get('WAITRESS_THREADS'),
        'cache_type': current_app.config.get('CACHE_TYPE'),
        'cache_dir': current_app.config.get('CACHE_DIR', ''),
        'trust_proxy': bool(current_app.config.get('TRUST_PROXY_HEADERS')),
        'cookie_secure': bool(current_app.config.get('SESSION_COOKIE_SECURE')),
        'app_version': current_app.config.get('APP_VERSION', ''),
        'schema_engine': current_app.config.get('SCHEMA_ENGINE', ''),
    }
    warnings = []
    if not db_info['ok']:
        warnings.append('数据库连接异常：' + (db_info['error'] or '未知错误'))
    if disk.get('percent', 0) >= 90:
        warnings.append(f"磁盘使用率已达 {disk['percent']}%，请尽快清理或扩容")
    logs_row = next((r for r in dir_rows if r['rel'] == 'logs'), None)
    if logs_row and logs_row['bytes'] > 500 * 1024 * 1024:
        warnings.append('logs 目录超过 500MB，建议归档/清理日志')
    return render_template('admin_health.html', db_info=db_info, disk=disk,
                           dir_rows=dir_rows, counts=counts,
                           runtime=runtime, warnings=warnings, now=now)


@admin_dashboard_bp.route('/admin/plugins')
@admin_login_required
def admin_plugins():
    """插件管理页：已加载的学习资源插件与休眠（已安装过但当前缺失）插件。"""
    from app.services import intro_plugins as ip
    loaded = list(ip.get_intro_plugins())
    loaded_keys = {p.builtin_key for p in loaded}
    rows = []
    for p in sorted(loaded, key=lambda x: (x.order, x.id)):
        rows.append({
            'id': p.id, 'builtin_key': p.builtin_key, 'title': p.title,
            'subject': p.subject, 'url_prefix': p.url_prefix,
            'directory': p.directory, 'installed': True,
        })
    known = ip.known_intro_plugins() or {}
    for key in sorted(known):
        if key in loaded_keys:
            continue
        info = known.get(key) or {}
        rows.append({
            'id': info.get('id') or '',
            'builtin_key': key,
            'title': info.get('title') or key,
            'subject': info.get('subject') or '',
            'url_prefix': info.get('url_prefix') or '',
            'directory': '',
            'installed': False,
        })
    base_dir = os.path.dirname(current_app.root_path)
    intro_dir = os.path.join(base_dir, 'Introduction')
    return render_template(
        'admin_plugins.html', rows=rows, intro_dir=intro_dir,
        intro_dir_exists=os.path.isdir(intro_dir))


_AUDIENCE_LABELS = {
    'students': '全体学生',
    'teachers': '全体教师',
    'all': '全体师生',
    'class': '指定班级学生',
}


@admin_dashboard_bp.route('/admin/announcements', methods=['GET', 'POST'])
@admin_login_required
def admin_announcements():
    """系统公告：向全体学生/教师或指定班级发送站内通知。"""
    from app.services.notifications import notify_many
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        body = (request.form.get('body') or '').strip()
        audience = (request.form.get('audience') or 'students').strip()
        if not title:
            flash('公告标题不能为空', 'danger')
            return redirect(url_for('admin_dashboard.admin_announcements'))
        if len(title) > 100:
            flash('公告标题不超过 100 字', 'danger')
            return redirect(url_for('admin_dashboard.admin_announcements'))
        if len(body) > 1000:
            flash('公告正文不超过 1000 字', 'danger')
            return redirect(url_for('admin_dashboard.admin_announcements'))
        if audience not in _AUDIENCE_LABELS:
            flash('公告对象无效', 'danger')
            return redirect(url_for('admin_dashboard.admin_announcements'))
        targets = []
        audience_text = _AUDIENCE_LABELS[audience]
        if audience == 'class':
            cid = parse_int(request.form.get('class_id'))
            cls = db.session.get(Class, cid) if cid else None
            if cls is None:
                flash('请选择要通知的班级', 'danger')
                return redirect(url_for('admin_dashboard.admin_announcements'))
            ids = [row[0] for row in db.session.query(Student.id).filter(
                Student.class_id == cls.id).all()]
            targets.append(('student', ids))
            audience_text = f'{cls.name} 学生'
        elif audience == 'students':
            targets.append(('student', [row[0] for row in db.session.query(
                Student.id).all()]))
        elif audience == 'teachers':
            targets.append(('teacher', [row[0] for row in db.session.query(
                Teacher.id).filter(Teacher.is_active.is_(True)).all()]))
        else:  # all
            targets.append(('student', [row[0] for row in db.session.query(
                Student.id).all()]))
            targets.append(('teacher', [row[0] for row in db.session.query(
                Teacher.id).filter(Teacher.is_active.is_(True)).all()]))
        total = 0
        for user_type, ids in targets:
            if ids:
                total += notify_many(
                    user_type, ids, 'system', title, body, '',
                    limit=len(ids))
        db.session.add(Log(
            user_id=session.get('admin_account_id') or 0, user_type='admin',
            action='发布系统公告',
            detail=f'{title}（{audience_text}，共 {total} 人）',
            time=datetime.now()))
        db.session.commit()
        flash(f'系统公告已发布，共通知 {total} 人', 'success')
        return redirect(url_for('admin_dashboard.admin_announcements'))
    classes = Class.query.order_by(Class.name).all()
    history = Log.query.filter_by(action='发布系统公告').order_by(
        Log.time.desc()).limit(20).all()
    return render_template('admin_announcements.html', classes=classes,
                           history=history)
