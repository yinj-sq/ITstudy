# -*- coding: utf-8 -*-
"""资源授权范围辅助：年级/学科解析、范围摘要与缓存失效。

自 app.blueprints.resources 拆分；resources 蓝图继续 re-export。
"""
from app.extensions import cache, db
from app.models import Subject, Teacher, resource_audience
from app.services.lesson_tree import _invalidate_study_caches


_DEFAULT_TEACHER_GRADES = (
    '一年级', '二年级', '三年级', '四年级', '五年级', '六年级',
    '七年级', '八年级', '九年级',
    '初一', '初二', '初三', '高一', '高二', '高三',
)


def _teacher_grade_options():
    """授权年级候选：常见年级 + 教师档案中已使用的自定义年级。"""
    used = {(g or '').strip() for (g,) in db.session.query(Teacher.grade).filter(
        Teacher.grade.isnot(None), Teacher.grade != '').distinct().all()}
    options = list(_DEFAULT_TEACHER_GRADES)
    options += sorted(used - set(options))
    return options


def _audience_rows(res_id):
    return db.session.execute(resource_audience.select().where(
        resource_audience.c.resource_id == res_id)).fetchall()


def _audience_summary(rows):
    if not rows:
        return '未配置授权'
    all_grades = any(row.grade is None for row in rows)
    all_subjects = any(row.subject_id is None for row in rows)
    grades = sorted({row.grade for row in rows if row.grade})
    subject_ids = {row.subject_id for row in rows if row.subject_id}
    subjects = Subject.query.filter(Subject.id.in_(subject_ids)).all() \
        if subject_ids else []
    grade_text = '不限年级' if all_grades else '、'.join(grades)
    subject_text = '不限学科' if all_subjects else '、'.join(
        s.name for s in subjects)
    return f'{grade_text} × {subject_text}'


def _audience_scope_for_template(res):
    rows = _audience_rows(res.id)
    return {
        'all_grades': any(row.grade is None for row in rows) if rows else True,
        'all_subjects': any(row.subject_id is None for row in rows)
        if rows else True,
        'grades': sorted({row.grade for row in rows if row.grade}),
        'subject_ids': {row.subject_id for row in rows if row.subject_id},
        'summary': _audience_summary(rows),
        'builtin_label': getattr(res, 'builtin_key', '') or '',
    }


def _parse_audience_scope(form):
    """解析授权表单：返回 (grade_values, subject_values, error)。

    grade_values/subject_values 为 None 表示该维度不限（通配）。交集语义：
    年级与学科需同时命中；两项都「不限」= 全体教师可用。
    """
    all_grades = form.get('all_grades') == '1'
    all_subjects = form.get('all_subjects') == '1'
    grades = sorted({g.strip() for g in form.getlist('grades') if g.strip()})
    subject_ids = sorted({int(s) for s in form.getlist('subject_ids')
                          if str(s).isdigit()})
    if not all_grades and not grades:
        return None, None, '请选择年级，或勾选「不限年级」'
    if not all_subjects and not subject_ids:
        return None, None, '请选择学科，或勾选「不限学科」'
    if subject_ids:
        valid = {s.id for s in Subject.query.filter(
            Subject.id.in_(subject_ids)).all()}
        if valid != set(subject_ids):
            return None, None, '授权学科不存在（可能已被删除），请刷新后重试'
    grade_values = [None] if all_grades else grades
    subject_values = [None] if all_subjects else subject_ids
    return grade_values, subject_values, None


def _apply_audience_scope(res, grade_values, subject_values):
    db.session.execute(resource_audience.delete().where(
        resource_audience.c.resource_id == res.id))
    for grade in grade_values:
        for subject_id in subject_values:
            db.session.execute(resource_audience.insert().values(
                resource_id=res.id, grade=grade, subject_id=subject_id))


def _invalidate_audience_caches():
    """授权变更：失效资源列表与班级范围缓存（含 scope 版本号）。"""
    _invalidate_study_caches()
    cache.delete('courseware:dir_map')
