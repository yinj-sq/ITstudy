# -*- coding: utf-8 -*-
"""内置信息科技题库：管理员概览/授权，教师浏览/检索/组卷。

权限口径：
- 管理员：可见题库、授权学科、重新导入；题库本体落在 Question 表，
  删除走题库管理页（有成绩/已入卷锁保护）。
- 教师：仅编辑模式（@teacher_edit_required）；任教学科命中任一授权
  学科才可用；只能管理自己创建的试卷；组卷直接把内置题挂到卷上
  （ExamQuestion 中间表，不复制副本——本体就在 Question 表）。
- 学生：试卷 is_active/is_visible 后走既有考试链路。
"""
from flask import (Blueprint, abort, current_app, flash, jsonify, redirect,
                   render_template, request, session, url_for)
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.decorators import admin_login_required, teacher_edit_required
from app.models import (Exam, ExamClassAccess, ExamQuestion, Question, Student,
                        Subject, Result,
                        link_questions_to_exam_bulk, resequence_exam,
                        exam_questions_ordered)
from app.services import exam_access, it_bank_import
from app.services.resource_access import teacher_classes, teacher_subject_ids
from app.utils import paginate_query

it_bank_bp = Blueprint('it_bank', __name__, url_prefix='')

_QTYPE_LABELS = {
    'single': '单选题', 'multiple': '多选题', 'judge': '判断题',
    'fill': '填空题', 'python_fill': 'Python填空题',
    'comprehensive': '综合题',
}


def _teacher_or_403():
    """教师授权校验：编辑模式 + 任教学科命中授权学科。"""
    teacher_id = session.get('teacher_id')
    if not it_bank_import.teacher_can_use_bank(teacher_id):
        abort(403)
    return teacher_id


# ═══════════════════════════════════════════════════════════════
#  管理员端
# ═══════════════════════════════════════════════════════════════

@it_bank_bp.route('/admin/it-bank')
@admin_login_required
def admin_it_bank():
    state = it_bank_import.import_state()
    counts = it_bank_import.bank_counts()
    subjects = Subject.query.order_by(Subject.sort_order, Subject.name).all()
    granted = it_bank_import.granted_subject_ids()
    return render_template('admin_it_bank.html', state=state,
                           counts=counts, subjects=subjects, granted=granted)


@it_bank_bp.route('/admin/it-bank/grants', methods=['POST'])
@admin_login_required
def admin_it_bank_grants():
    subject_ids = {int(x) for x in request.form.getlist('subject_ids')
                   if str(x).isdigit()}
    try:
        it_bank_import.set_grants(subject_ids)
    except ValueError as exc:
        abort(400, str(exc))
    flash('信息科技题库授权已保存', 'success')
    return redirect(url_for('it_bank.admin_it_bank'))


@it_bank_bp.route('/admin/it-bank/import', methods=['POST'])
@admin_login_required
def admin_it_bank_import():
    started = it_bank_import.retry_import()
    if started:
        flash('已开始导入信息科技题库，请稍后刷新查看进度', 'success')
    else:
        flash('导入正在进行或数据源缺失，请稍后查看状态', 'warning')
    return redirect(url_for('it_bank.admin_it_bank'))


# ═══════════════════════════════════════════════════════════════
#  教师端（编辑模式 + 学科授权）
# ═══════════════════════════════════════════════════════════════

@it_bank_bp.route('/teacher/it-bank')
@teacher_edit_required
def teacher_it_bank():
    teacher_id = _teacher_or_403()
    args = request.args
    from sqlalchemy.orm import selectinload
    from sqlalchemy import func
    pagination = paginate_query(
        it_bank_import.bank_query(args).options(selectinload(Question.sub_questions)).order_by(Question.id),
        default_per_page=20, max_per_page=50)
    items = []
    for q in pagination.items:
        subs = q.sub_questions if q.question_type == 'comprehensive' else []
        items.append({'q': q, 'subs': subs})
    my_exams = (Exam.query.filter_by(teacher_id=teacher_id)
                .order_by(Exam.id.desc()).all())
    subject_ids = teacher_subject_ids(teacher_id)
    # 管理员按学科共享的试卷（teacher_id 为空、所属学科命中任教科目）：
    # 教师端“我的试卷”只列本人创建的卷，此前这类学科模拟卷在教师端不可见。
    shared_exams = (Exam.query.filter(Exam.teacher_id.is_(None),
                                      Exam.subject_id.in_(subject_ids))
                    .order_by(Exam.id).all()) if subject_ids else []
    all_exam_ids = [e.id for e in my_exams + shared_exams]
    exam_question_counts = dict(
        db.session.query(ExamQuestion.exam_id, func.count())
        .filter(ExamQuestion.exam_id.in_(all_exam_ids))
        .group_by(ExamQuestion.exam_id).all()) if all_exam_ids else {}
    exam_access_counts = exam_access.access_counts_by_exam(all_exam_ids)
    return render_template(
        'teacher_it_bank.html', items=items, pagination=pagination,
        my_exams=my_exams, shared_exams=shared_exams,
        exam_question_counts=exam_question_counts,
        exam_access_counts=exam_access_counts,
        import_state=it_bank_import.import_state(),
        qtype_labels=_QTYPE_LABELS,
        sources=it_bank_import.source_groups())


@it_bank_bp.route('/teacher/it-bank/exams', methods=['POST'])
@teacher_edit_required
def teacher_it_bank_create_exam():
    teacher_id = _teacher_or_403()
    title = (request.form.get('title') or '').strip()
    if not title:
        title = f'信息科技卷-{Exam.query.filter_by(teacher_id=teacher_id).count() + 1}'
    exam_mode = request.form.get('exam_mode', 'exam')
    if exam_mode not in ('exam', 'practice'):
        exam_mode = 'exam'
    duration = request.form.get('duration', type=int)
    if exam_mode == 'practice':
        duration = None
    elif not duration or duration < 1:
        duration = 60
    from app.services.resource_access import teacher_subject_ids
    subject_id = min(it_bank_import.granted_subject_ids() & teacher_subject_ids(teacher_id))
    # 试卷名称全局唯一：重名时自动追加序号，避免 IntegrityError 500
    # （管理员创建同口径校验；此前重名直接 500）
    base, n = title[:100], 2
    while Exam.query.filter_by(name=base).first():
        base = f'{title[:100]}-{n}'
        n += 1
    exam = Exam(name=base, subject_id=subject_id, teacher_id=teacher_id,
                is_active=True, is_visible=True, is_enabled=False,
                exam_mode=exam_mode, duration=duration,
                allow_view_results=False)
    db.session.add(exam)
    try:
        db.session.commit()
    except IntegrityError:
        # 并发窗口内撞名兜底
        db.session.rollback()
        flash('试卷名称已存在，请使用其他名称', 'danger')
        return redirect(url_for('it_bank.teacher_it_bank'))
    flash(f'试卷「{exam.name}」已创建，请选题组卷', 'success')
    return redirect(url_for('it_bank.teacher_it_bank'))


def _own_exam(exam_id, teacher_id):
    exam = db.session.get(Exam, exam_id)
    if not exam or exam.teacher_id != teacher_id:
        abort(403)
    return exam


def _readable_exam(exam_id, teacher_id):
    """可查看的试卷：本人创建的卷，或管理员按学科共享的卷（只读）。"""
    exam = db.session.get(Exam, exam_id)
    if not exam:
        abort(404)
    if exam.teacher_id == teacher_id:
        return exam
    from app.services.resource_access import teacher_subject_ids
    if exam.teacher_id is None and exam.subject_id in teacher_subject_ids(teacher_id):
        return exam
    abort(403)


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/deliver')
@teacher_edit_required
def teacher_it_bank_deliver_exam(exam_id):
    """按任教班级发卷/收卷页面。"""
    teacher_id = _teacher_or_403()
    exam = _readable_exam(exam_id, teacher_id)
    classes = teacher_classes(teacher_id)
    class_ids = [c.id for c in classes]
    student_counts = dict(db.session.query(
        Student.class_id, func.count(Student.id)
    ).filter(Student.class_id.in_(class_ids)).group_by(
        Student.class_id).all()) if class_ids else {}
    submitted_counts = dict(db.session.query(
        Student.class_id, func.count(Result.id)
    ).join(Student, Student.id == Result.student_id).filter(
        Result.exam_id == exam_id,
        Student.class_id.in_(class_ids),
    ).group_by(Student.class_id).all()) if class_ids else {}
    access_by_class = exam_access.class_access_map(exam_id, class_ids)
    practice = exam_access.is_practice(exam)
    noun = '练习' if practice else '卷'
    rows = []
    for cls in classes:
        access = access_by_class.get(cls.id)
        released = exam.is_enabled or bool(access and access.released_at)
        collected = exam.is_collected or bool(access and access.collected_at)
        if exam.is_collected:
            status, badge = f'已收{noun}（管理员）', 'secondary'
        elif collected:
            status, badge = f'已收{noun}', 'warning'
        elif exam.is_enabled:
            status, badge = '已发卷（全局）', 'success'
        elif released:
            status, badge = f'已发{noun}', 'success'
        else:
            status, badge = f'未发{noun}', 'light'
        rows.append({
            'cls': cls,
            'students': student_counts.get(cls.id, 0),
            'submitted': submitted_counts.get(cls.id, 0),
            'status': status,
            'badge': badge,
            'released': released,
            'collected': collected,
            'can_release': bool(exam.is_active and exam.is_visible
                                and not exam.is_collected
                                and not collected and not released),
            'can_collect': bool(not exam.is_collected and not collected
                                and released),
        })
    return render_template(
        'teacher_it_bank_exam_deliver.html', exam=exam, rows=rows,
        question_count=len(exam_questions_ordered(exam.id)),
        global_collected=exam.is_collected, global_enabled=exam.is_enabled)


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/release',
                  methods=['POST'])
@teacher_edit_required
def teacher_it_bank_release_exam(exam_id):
    teacher_id = _teacher_or_403()
    exam = _readable_exam(exam_id, teacher_id)
    class_id = request.form.get('class_id', type=int)
    if not exam_access.teacher_class_allowed(teacher_id, class_id):
        abort(403)
    ok, message = exam_access.release_class(exam, class_id, teacher_id)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('it_bank.teacher_it_bank_deliver_exam',
                            exam_id=exam_id))


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/collect',
                  methods=['POST'])
@teacher_edit_required
def teacher_it_bank_collect_exam(exam_id):
    teacher_id = _teacher_or_403()
    exam = _readable_exam(exam_id, teacher_id)
    class_id = request.form.get('class_id', type=int)
    if not exam_access.teacher_class_allowed(teacher_id, class_id):
        abort(403)
    ok, message = exam_access.collect_class(exam, class_id, teacher_id)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('it_bank.teacher_it_bank_deliver_exam',
                            exam_id=exam_id))


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/toggle',
                  methods=['POST'])
@teacher_edit_required
def teacher_it_bank_toggle_exam(exam_id):
    teacher_id = _teacher_or_403()
    exam = _own_exam(exam_id, teacher_id)
    exam.is_enabled = not exam.is_enabled
    db.session.commit()
    flash('试卷状态已更新', 'success')
    return redirect(url_for('it_bank.teacher_it_bank'))


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/delete',
                  methods=['POST'])
@teacher_edit_required
def teacher_it_bank_delete_exam(exam_id):
    teacher_id = _teacher_or_403()
    exam = _own_exam(exam_id, teacher_id)
    from app.blueprints.exam_management import exam_compose_lock_message
    lock = exam_compose_lock_message(exam_id)
    if lock:
        flash(lock, 'danger')
        return redirect(url_for('it_bank.teacher_it_bank'))
    try:
        from sqlalchemy import text as _sql_text
        from app.models import AnswerBehavior as _AnswerBehavior
        from app.models import ExamAttempt as _ExamAttempt
        ExamClassAccess.query.filter_by(exam_id=exam_id).delete(
            synchronize_session=False)
        _ExamAttempt.query.filter_by(exam_id=exam_id).delete(
            synchronize_session=False)
        _AnswerBehavior.query.filter_by(exam_id=exam_id).delete(
            synchronize_session=False)
        ExamQuestion.query.filter_by(exam_id=exam_id).delete(
            synchronize_session=False)
        # 题目本体保留在题库：仅解除来源卷溯源引用，避免 FK 阻止删卷
        db.session.execute(
            _sql_text('UPDATE question SET exam_id = NULL WHERE exam_id = :e'),
            {'e': exam_id})
        db.session.delete(exam)
        db.session.commit()
        flash('试卷已删除', 'success')
        return redirect(url_for('it_bank.teacher_it_bank'))
    except Exception:
        db.session.rollback()
        current_app.logger.error('删除教师试卷失败: exam_id=%s', exam_id, exc_info=True)
        flash('试卷删除失败，请稍后重试', 'danger')
        return redirect(url_for('it_bank.teacher_it_bank'))


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/compose',
                  methods=['POST'])
@teacher_edit_required
def teacher_it_bank_compose(exam_id):
    """内置题直接挂卷（本体就在 Question 表，不复制副本）。"""
    teacher_id = _teacher_or_403()
    _own_exam(exam_id, teacher_id)
    from app.blueprints.exam_management import exam_compose_lock_message
    lock = exam_compose_lock_message(exam_id)
    if lock:
        return jsonify({'success': False, 'message': lock}), 409
    data = request.get_json(silent=True) or {}
    ids = data.get('question_ids') if isinstance(data, dict) else None
    if not isinstance(ids, list) or not 0 < len(ids) <= 2000 or \
            not all(type(i) is int and 0 < i <= 2147483647 for i in ids):
        return jsonify({'success': False,
                        'message': 'question_ids 必须为非空正整数数组'}), 400
    from app.services.it_bank_import import _BACKGROUND_PREFIX
    bank = {qid for (qid,) in db.session.query(Question.id).filter(
        Question.id.in_(ids),
        Question.is_builtin.is_(True),
        Question.background.like(f'{_BACKGROUND_PREFIX}%')).all()}
    missing = [i for i in ids if i not in bank]
    if missing:
        return jsonify({'success': False,
                        'message': f'内置题目不存在: {missing[:5]}'}), 404
    added = link_questions_to_exam_bulk(ids, exam_id)
    resequence_exam(exam_id)
    db.session.commit()
    return jsonify({'success': True, 'added': added,
                    'message': f'已加入 {added} 题（重复题自动跳过）'})


def _paper_show_flags(exam):
    """卷面/导出是否携带答案与解析：查询参数优先，缺省沿用试卷设置。"""
    def flag(name, default):
        raw = request.args.get(name)
        if raw is None:
            return default
        return raw.strip().lower() in ('1', 'true', 'on', 'yes')

    return (flag('answers', exam.paper_show_answers is not False),
            flag('analysis', exam.paper_show_analysis is not False))


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/view')
@teacher_edit_required
def teacher_it_bank_view_exam(exam_id):
    """查看试卷卷面（本人卷或管理员按学科共享的卷，含综合题子题与 Python 空位）。"""
    teacher_id = _teacher_or_403()
    exam = _readable_exam(exam_id, teacher_id)
    questions = exam_questions_ordered(exam.id)
    show_answers, show_analysis = _paper_show_flags(exam)
    return render_template('teacher_it_bank_exam_view.html', exam=exam,
                           questions=questions, show_answers=show_answers,
                           show_analysis=show_analysis)


@it_bank_bp.route('/teacher/it-bank/exams/<int:exam_id>/export')
@teacher_edit_required
def teacher_it_bank_export(exam_id):
    """导出试卷：HTML / Markdown 下载（可按需携带答案与解析）。"""
    from io import BytesIO
    from flask import send_file
    teacher_id = _teacher_or_403()
    exam = _readable_exam(exam_id, teacher_id)
    questions = exam_questions_ordered(exam.id)
    fmt = request.args.get('fmt', 'html')
    if fmt not in ('html', 'md'):
        abort(400)
    from app.services.it_bank_import import export_exam_paper
    show_answers, show_analysis = _paper_show_flags(exam)
    content = export_exam_paper(exam, questions, fmt,
                                show_answers=show_answers,
                                show_analysis=show_analysis)
    data = content.encode('utf-8')
    name = (exam.name or f'试卷{exam.id}').replace('/', '-').replace('\\', '-')
    if fmt == 'html':
        return send_file(BytesIO(data), as_attachment=True,
                         download_name=f'{name}.html',
                         mimetype='text/html; charset=utf-8')
    return send_file(BytesIO(data), as_attachment=True,
                     download_name=f'{name}.md',
                     mimetype='text/markdown; charset=utf-8')
