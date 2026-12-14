# -*- coding: utf-8 -*-
"""按班级的试卷发卷/收卷状态与有效可见性。

全局 ``Exam.is_active/is_visible/is_enabled/is_collected`` 仍是管理员硬开关：
- is_enabled=True：所有班级可见/可答（旧语义）
- is_collected=True：所有班级已收卷
- 教师按班操作只写 ``exam_class_access``，不影响其他班级。
"""
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.extensions import cache, db
from app.models import Exam, ExamClassAccess, Student
from app.services.resource_access import teacher_class_ids, teacher_subject_ids


def student_class_id(student_id=None, session_class_id=None):
    """解析学生当前班级：会话优先，回退学生表。"""
    if session_class_id:
        try:
            return int(session_class_id)
        except (TypeError, ValueError):
            return None
    if student_id:
        row = db.session.query(Student.class_id).filter(
            Student.id == student_id).first()
        return row[0] if row else None
    return None


def class_access(exam_id, class_id):
    if not exam_id or not class_id:
        return None
    return ExamClassAccess.query.filter_by(
        exam_id=exam_id, class_id=class_id).first()


def class_access_map(exam_id, class_ids=None):
    query = ExamClassAccess.query.filter_by(exam_id=exam_id)
    if class_ids is not None:
        query = query.filter(ExamClassAccess.class_id.in_(set(class_ids)))
    return {row.class_id: row for row in query.all()}


def access_map_for_exams(exam_ids, class_id):
    """列表页一次取全：{exam_id: access}。"""
    ids = {int(i) for i in exam_ids if i}
    if not ids or not class_id:
        return {}
    rows = ExamClassAccess.query.filter(
        ExamClassAccess.exam_id.in_(ids),
        ExamClassAccess.class_id == class_id).all()
    return {row.exam_id: row for row in rows}


def released_exam_ids_subquery(class_id):
    return select(ExamClassAccess.exam_id).where(
        ExamClassAccess.class_id == class_id,
        ExamClassAccess.released_at.isnot(None))


def collected_exam_ids_subquery(class_id):
    return select(ExamClassAccess.exam_id).where(
        ExamClassAccess.class_id == class_id,
        ExamClassAccess.collected_at.isnot(None))


def is_practice(exam):
    return bool(exam and getattr(exam, 'exam_mode', 'exam') == 'practice')


def visible_exam_condition(class_id):
    """学生列表条件：考试看全局启用或本班已发；练习只看本班已发练习。"""
    if not class_id:
        return db.and_(Exam.is_enabled.is_(True),
                       Exam.exam_mode != 'practice')
    return db.or_(
        db.and_(Exam.is_enabled.is_(True),
                Exam.exam_mode != 'practice'),
        Exam.id.in_(released_exam_ids_subquery(class_id)),
    )


def effective_released(exam, class_id, access=None):
    if not exam:
        return False
    if is_practice(exam):
        if not class_id:
            return False
        access = access if access is not None else class_access(
            exam.id, class_id)
        return bool(access and access.released_at)
    if exam.is_enabled:
        return True
    if not class_id:
        return False
    access = access if access is not None else class_access(exam.id, class_id)
    return bool(access and access.released_at)


def effective_collected(exam, class_id, access=None):
    if not exam:
        return False
    if exam.is_collected:
        return True
    if not class_id:
        return False
    access = access if access is not None else class_access(exam.id, class_id)
    return bool(access and access.collected_at)


def effective_collected_at(exam, class_id, access=None):
    """有效收卷时间：班级收卷优先，其次全局收卷时间（练习同样适用）。"""
    if not exam:
        return None
    if class_id:
        access = access if access is not None else class_access(
            exam.id, class_id)
        if access and access.collected_at:
            return access.collected_at
    return getattr(exam, 'collected_at', None)


def exam_available(exam, class_id):
    return bool(exam and exam.is_active and exam.is_visible
                and effective_released(exam, class_id))


def exam_states_for_exams(exams, class_id):
    """列表页每卷的班级有效状态：{id: {'released','collected','access'}}。"""
    exams = list(exams)
    access_by_exam = access_map_for_exams([e.id for e in exams], class_id)
    return {
        e.id: {
            'released': effective_released(e, class_id,
                                           access_by_exam.get(e.id)),
            'collected': effective_collected(e, class_id,
                                             access_by_exam.get(e.id)),
            'access': access_by_exam.get(e.id),
        }
        for e in exams
    }


def access_counts_by_exam(exam_ids):
    """管理员/教师试卷列表：每卷已发/已收班级数。"""
    ids = {int(i) for i in exam_ids if i}
    result = {i: {'released': 0, 'collected': 0} for i in ids}
    if not ids:
        return result
    released = dict(db.session.query(
        ExamClassAccess.exam_id, func.count()
    ).filter(
        ExamClassAccess.exam_id.in_(ids),
        ExamClassAccess.released_at.isnot(None),
    ).group_by(ExamClassAccess.exam_id).all())
    collected = dict(db.session.query(
        ExamClassAccess.exam_id, func.count()
    ).filter(
        ExamClassAccess.exam_id.in_(ids),
        ExamClassAccess.collected_at.isnot(None),
    ).group_by(ExamClassAccess.exam_id).all())
    for exam_id in ids:
        result[exam_id]['released'] = released.get(exam_id, 0)
        result[exam_id]['collected'] = collected.get(exam_id, 0)
    return result


def teacher_can_manage_exam(teacher_id, exam):
    """教师可管理：本人创建的卷，或管理员按学科共享且任教学科命中。"""
    if not teacher_id or not exam:
        return False
    if exam.teacher_id == teacher_id:
        return True
    return bool(exam.teacher_id is None and exam.subject_id
                and exam.subject_id in teacher_subject_ids(teacher_id))


def teacher_class_allowed(teacher_id, class_id):
    return bool(class_id and class_id in teacher_class_ids(teacher_id))


def status_cache_key(exam_id, class_id):
    epoch = cache.get(f'exam:collected:epoch:{exam_id}') or 0
    return f'exam:collected:{exam_id}:{class_id or 0}:{epoch}'


def bump_collected_epoch(exam_id):
    try:
        cache.set(f'exam:collected:epoch:{exam_id}', datetime.now().timestamp(),
                  timeout=86400)
    except Exception:
        pass


def cached_collected(exam, class_id):
    """轮询用：本班有效收卷状态（2 秒缓存 + 纪元失效）。"""
    key = status_cache_key(exam.id, class_id)
    value = cache.get(key)
    if value is None:
        value = effective_collected(exam, class_id)
        try:
            cache.set(key, value, timeout=2)
        except Exception:
            pass
    return bool(value)


def _invalidate_lists():
    try:
        from app.utils import invalidate_exam_list_cache
        invalidate_exam_list_cache()
    except Exception:
        pass


def release_class(exam, class_id, teacher_id):
    """教师把试卷/练习发给本班（幂等）。返回 (ok, message)。"""
    practice = is_practice(exam)
    noun = '练习' if practice else '试卷'
    if not exam or not class_id:
        return False, '缺少班级'
    if exam.is_collected:
        return False, f'管理员已全局收{noun}，不能再发{noun}'
    if not exam.is_active or not exam.is_visible:
        return False, f'{noun}未激活或已隐藏，不能发放'
    access = class_access(exam.id, class_id)
    if access and access.collected_at:
        return False, f'本班已收{noun}，如需重发请先删除本班成绩'
    if access and access.released_at:
        return True, f'本班已发{noun}'
    try:
        if access is None:
            access = ExamClassAccess(exam_id=exam.id, class_id=class_id)
            db.session.add(access)
        access.released_at = datetime.now()
        access.released_by = teacher_id
        access.collected_at = None
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        access = class_access(exam.id, class_id)
        if access and access.released_at:
            return True, f'本班已发{noun}'
        return False, f'发放{noun}失败，请重试'
    bump_collected_epoch(exam.id)
    _invalidate_lists()
    return True, f'已发{noun}到本班'


def collect_class(exam, class_id, teacher_id):
    """教师收回本班试卷/练习（只影响本班）。"""
    noun = '练习' if is_practice(exam) else '试卷'
    if not exam or not class_id:
        return False, '缺少班级'
    if exam.is_collected:
        return False, f'管理员已全局收{noun}'
    access = class_access(exam.id, class_id)
    released = effective_released(exam, class_id, access)
    if not released:
        return False, f'本班尚未发{noun}'
    if access and access.collected_at:
        return True, f'本班已收{noun}'
    try:
        if access is None:
            access = ExamClassAccess(exam_id=exam.id, class_id=class_id)
            db.session.add(access)
        access.collected_at = datetime.now()
        if access.released_at is None:
            access.released_at = datetime.now()
        if access.released_by is None and teacher_id:
            access.released_by = teacher_id
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        access = class_access(exam.id, class_id)
        if access and access.collected_at:
            return True, f'本班已收{noun}'
        return False, f'收{noun}失败，请重试'
    bump_collected_epoch(exam.id)
    _invalidate_lists()
    return True, f'本班已收{noun}'
