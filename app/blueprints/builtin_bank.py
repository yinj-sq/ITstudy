# -*- coding: utf-8 -*-
"""内置高考数学题库：管理员概览/授权，教师浏览/检索/组卷。

权限口径：
- 管理员：可见题库、授权学科、重新导入；题库本体无删除入口（不可删除）。
- 教师：仅编辑模式（@teacher_edit_required）；任教学科命中任一授权学科
  才可用；只能管理自己创建的试卷；试卷由复制副本组成（Question 表
  is_builtin=True / gaokao_source_id 去重复用），判分/考试走既有链路。
"""
from flask import (Blueprint, abort, current_app, flash, jsonify, redirect,
                   render_template, request, session, url_for)
import re

from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.decorators import admin_login_required, teacher_edit_required
from app.models import (Exam, ExamClassAccess, ExamQuestion, GaokaoKp, GaokaoOption,
                        GaokaoPaper, GaokaoQuestion, Question, Subject,
                        link_questions_to_exam_bulk, resequence_exam)
from app.services import gaokao_import
from app.utils import paginate_query

builtin_bank_bp = Blueprint('builtin_bank', __name__, url_prefix='')

_QTYPE_MAP = {
    'single_choice': 'single',
    'multi_choice': 'multiple',
    'fill_blank': 'fill',
    'free_response': 'short_answer',
    'proof': 'short_answer',
}
_QTYPE_LABELS = {
    'single_choice': '单选题', 'multi_choice': '多选题',
    'fill_blank': '填空题', 'free_response': '解答题', 'proof': '证明题',
}


def _bank_query(args):
    """内置题库检索（年份/地区/卷/题型/知识点/关键词）。"""
    query = GaokaoQuestion.query.join(GaokaoPaper)
    year = args.get('year', type=int)
    region = (args.get('region') or '').strip()
    paper_id = args.get('paper_id', type=int)
    qtype = (args.get('qtype') or '').strip()
    kp_id = args.get('kp_id', type=int)
    keyword = (args.get('q') or '').strip()
    if year:
        query = query.filter(GaokaoPaper.year == year)
    if region:
        query = query.filter(GaokaoPaper.region.like(f'%{region}%'))
    if paper_id:
        query = query.filter(GaokaoQuestion.paper_id == paper_id)
    if qtype in _QTYPE_MAP:
        query = query.filter(GaokaoQuestion.qtype == qtype)
    if kp_id:
        from app.models import GaokaoQuestionKp
        query = query.join(GaokaoQuestionKp,
                           GaokaoQuestionKp.question_id == GaokaoQuestion.id
                           ).filter(GaokaoQuestionKp.kp_id == kp_id)
    if keyword:
        like = f'%{keyword}%'
        query = query.filter(db.or_(GaokaoQuestion.stem_text.like(like),
                                    GaokaoQuestion.stem_html.like(like)))
    return query


def _search_context(args):
    """检索页公共上下文：筛选下拉数据。"""
    papers = GaokaoPaper.query.order_by(
        GaokaoPaper.year.desc(), GaokaoPaper.code).all()
    years = sorted({p.year for p in papers}, reverse=True)
    regions = sorted({p.region for p in papers if p.region})
    kps = (GaokaoKp.query.order_by(GaokaoKp.code).all()
           if gaokao_import.import_state() == 'done' else [])
    return {'papers': papers, 'years': years, 'regions': regions,
            'kps': kps, 'qtype_labels': _QTYPE_LABELS}


def _teacher_or_403():
    """教师授权校验：编辑模式 + 任教学科命中授权学科。"""
    teacher_id = session.get('teacher_id')
    if not gaokao_import.teacher_can_use_bank(teacher_id):
        abort(403)
    return teacher_id


# ═══════════════════════════════════════════════════════════════
#  管理员端
# ═══════════════════════════════════════════════════════════════


@builtin_bank_bp.route('/admin/builtin-bank')
@admin_login_required
def admin_builtin_bank():
    state = gaokao_import.import_state()
    counts = gaokao_import.bank_counts()
    subjects = Subject.query.order_by(Subject.sort_order, Subject.name).all()
    granted = gaokao_import.granted_subject_ids()
    return render_template('admin_builtin_bank.html', state=state,
                           counts=counts, subjects=subjects,
                           granted=granted)


@builtin_bank_bp.route('/admin/builtin-bank/grants', methods=['POST'])
@admin_login_required
def admin_builtin_bank_grants():
    subject_ids = {int(x) for x in request.form.getlist('subject_ids')
                   if str(x).isdigit()}
    gaokao_import.set_grants(subject_ids)
    flash('高考题库授权已保存', 'success')
    return redirect(url_for('builtin_bank.admin_builtin_bank'))


@builtin_bank_bp.route('/admin/builtin-bank/import', methods=['POST'])
@admin_login_required
def admin_builtin_bank_import():
    started = gaokao_import.retry_import()
    if started:
        flash('已开始导入高考题库，请稍后刷新查看进度', 'success')
    else:
        flash('导入正在进行或数据源缺失，请稍后查看状态', 'warning')
    return redirect(url_for('builtin_bank.admin_builtin_bank'))


@builtin_bank_bp.route('/admin/builtin-bank/browse')
@admin_login_required
def admin_builtin_bank_browse():
    args = request.args
    pagination = paginate_query(
        _bank_query(args), default_per_page=20, max_per_page=50)
    items = []
    for q in pagination.items:
        options = (GaokaoOption.query.filter_by(question_id=q.id)
                   .order_by(GaokaoOption.label).all())
        items.append({'q': q, 'options': options})
    ctx = _search_context(args)
    return render_template(
        'builtin_bank_browse.html', items=items, pagination=pagination,
        editable=True, **ctx)


@builtin_bank_bp.route('/admin/builtin-bank/questions/<int:question_id>/edit',
                       methods=['GET', 'POST'])
@admin_login_required
def admin_builtin_bank_edit_question(question_id):
    """管理员修订内置高考题：改题干/选项/答案/解析/分值。

    题库本体在 GaokaoQuestion；已组卷的 Question 副本通过
    refresh_question_copies 同步（在考副本会先被锁拦截）。
    """
    question = db.get_or_404(GaokaoQuestion, question_id)
    options = (GaokaoOption.query.filter_by(question_id=question.id)
               .order_by(GaokaoOption.label).all())
    if request.method == 'POST':
        from math import isfinite
        qtype = (request.form.get('qtype') or '').strip()
        if qtype not in _QTYPE_LABELS:
            flash('题型无效', 'danger')
            return redirect(url_for(
                'builtin_bank.admin_builtin_bank_edit_question',
                question_id=question.id))
        score = request.form.get('score', type=float)
        if score is None or not isfinite(score) or score <= 0:
            flash('分值必须为正数', 'danger')
            return redirect(url_for(
                'builtin_bank.admin_builtin_bank_edit_question',
                question_id=question.id))
        stem_html = (request.form.get('stem_html') or '').strip()
        stem_text = (request.form.get('stem_text') or '').strip()
        if not stem_html and not stem_text:
            flash('题干不能为空', 'danger')
            return redirect(url_for(
                'builtin_bank.admin_builtin_bank_edit_question',
                question_id=question.id))
        if not stem_text:
            stem_text = re.sub(r'<[^>]+>', '', stem_html).strip()

        labels = request.form.getlist('option_label')
        contents = request.form.getlist('option_content')
        correct = {v.strip().upper() for v in request.form.getlist(
            'option_correct') if v.strip()}
        rows = []
        seen = set()
        for label, content in zip(labels, contents):
            label = (label or '').strip().upper()
            content = (content or '').strip()
            if not label and not content:
                continue
            if (not re.fullmatch(r'[A-H]', label) or label in seen
                    or not content):
                flash('选项需填写 A–H 的唯一字母和内容', 'danger')
                return redirect(url_for(
                    'builtin_bank.admin_builtin_bank_edit_question',
                    question_id=question.id))
            seen.add(label)
            rows.append((label, content))

        from app.blueprints.questions import _question_lock_message
        from app.models import Question
        copies = Question.query.filter_by(
            gaokao_source_id=question.id).all()
        for copy in copies:
            lock = _question_lock_message(copy)
            if lock:
                flash(f'该题已组卷：{lock}', 'danger')
                return redirect(url_for(
                    'builtin_bank.admin_builtin_bank_edit_question',
                    question_id=question.id))

        answer_text = (request.form.get('answer_text') or '').strip()
        if qtype in gaokao_import._CHOICE_TYPES and correct:
            answer_text = ''.join(sorted(correct))
        question.qtype = qtype
        question.stem_html = stem_html or None
        question.stem_text = stem_text or None
        question.answer_text = answer_text
        question.solution_text = (request.form.get(
            'solution_text') or '').strip()
        question.score = score
        question.option_count = len(rows)

        existing = {opt.label: opt for opt in options}
        for label, content in rows:
            opt = existing.pop(label, None)
            if opt is None:
                opt = GaokaoOption(question_id=question.id, label=label)
                db.session.add(opt)
            opt.content = content
            opt.is_correct = label in correct
        for opt in existing.values():
            db.session.delete(opt)
        db.session.commit()

        updated = gaokao_import.refresh_question_copies(
            source_id=question.id)
        flash(f'内置题已保存；同步 {updated} 个已组卷副本', 'success')
        return redirect(url_for('builtin_bank.admin_builtin_bank_browse'))

    return render_template(
        'admin_builtin_question_edit.html', question=question,
        options=options, qtype_labels=_QTYPE_LABELS)


# ═══════════════════════════════════════════════════════════════
#  教师端（编辑模式 + 学科授权）
# ═══════════════════════════════════════════════════════════════


@builtin_bank_bp.route('/teacher/builtin-bank')
@teacher_edit_required
def teacher_builtin_bank():
    teacher_id = _teacher_or_403()
    args = request.args
    pagination = paginate_query(
        _bank_query(args), default_per_page=20, max_per_page=50)
    items = []
    for q in pagination.items:
        options = (GaokaoOption.query.filter_by(question_id=q.id)
                   .order_by(GaokaoOption.label).all())
        items.append({'q': q, 'options': options})
    my_exams = (Exam.query.filter_by(teacher_id=teacher_id)
                .order_by(Exam.id.desc()).all())
    from app.models import exam_questions_flat
    exam_question_counts = {e.id: len(exam_questions_flat(e.id))
                            for e in my_exams}
    ctx = _search_context(args)
    return render_template(
        'teacher_builtin_bank.html', items=items, pagination=pagination,
        my_exams=my_exams, exam_question_counts=exam_question_counts,
        import_state=gaokao_import.import_state(), **ctx)


@builtin_bank_bp.route('/teacher/builtin-bank/exams', methods=['POST'])
@teacher_edit_required
def teacher_builtin_bank_create_exam():
    teacher_id = _teacher_or_403()
    title = (request.form.get('title') or '').strip()
    if not title:
        title = f'高考卷-{Exam.query.filter_by(teacher_id=teacher_id).count() + 1}'
    exam_mode = request.form.get('exam_mode', 'exam')
    if exam_mode not in ('exam', 'practice'):
        exam_mode = 'exam'
    duration = request.form.get('duration', type=int)
    if exam_mode == 'practice':
        duration = None
    elif not duration or duration < 1:
        duration = 60
    granted = sorted(gaokao_import.granted_subject_ids())
    subject_id = granted[0] if granted else None
    # 试卷名称全局唯一：重名时自动追加序号，避免 IntegrityError 500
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
        return redirect(url_for('builtin_bank.teacher_builtin_bank'))
    flash(f'试卷「{exam.name}」已创建，请选题组卷', 'success')
    return redirect(url_for('builtin_bank.teacher_builtin_bank'))


def _own_exam(exam_id, teacher_id):
    exam = db.session.get(Exam, exam_id)
    if not exam or exam.teacher_id != teacher_id:
        abort(403)
    return exam


@builtin_bank_bp.route('/teacher/builtin-bank/exams/<int:exam_id>/toggle',
                       methods=['POST'])
@teacher_edit_required
def teacher_builtin_bank_toggle_exam(exam_id):
    teacher_id = _teacher_or_403()
    exam = _own_exam(exam_id, teacher_id)
    if exam.exam_mode == 'practice':
        # 练习按班发放（exam_class_access），全局启用对学生列表无效
        flash('练习卷请使用「按班收发」发给任教班级，不支持全局启用/停用', 'warning')
        return redirect(url_for('builtin_bank.teacher_builtin_bank'))
    exam.is_enabled = not exam.is_enabled
    db.session.commit()
    flash('试卷状态已更新', 'success')
    return redirect(url_for('builtin_bank.teacher_builtin_bank'))


@builtin_bank_bp.route('/teacher/builtin-bank/exams/<int:exam_id>/delete',
                       methods=['POST'])
@teacher_edit_required
def teacher_builtin_bank_delete_exam(exam_id):
    teacher_id = _teacher_or_403()
    exam = _own_exam(exam_id, teacher_id)
    from app.blueprints.exam_management import exam_compose_lock_message
    lock = exam_compose_lock_message(exam_id)
    if lock:
        flash(lock, 'danger')
        return redirect(url_for('builtin_bank.teacher_builtin_bank'))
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
        return redirect(url_for('builtin_bank.teacher_builtin_bank'))
    except Exception:
        db.session.rollback()
        current_app.logger.error('删除教师试卷失败: exam_id=%s', exam_id, exc_info=True)
        flash('试卷删除失败，请稍后重试', 'danger')
        return redirect(url_for('builtin_bank.teacher_builtin_bank'))


@builtin_bank_bp.route('/teacher/builtin-bank/exams/<int:exam_id>/compose',
                       methods=['POST'])
@teacher_edit_required
def teacher_builtin_bank_compose(exam_id):
    """内置题库选题入卷：复制到 Question（同源复用副本）后挂卷。"""
    teacher_id = _teacher_or_403()
    _own_exam(exam_id, teacher_id)
    from app.blueprints.exam_management import exam_compose_lock_message
    lock = exam_compose_lock_message(exam_id)
    if lock:
        return jsonify({'success': False, 'message': lock}), 409
    data = request.get_json(silent=True) or {}
    ids = data.get('question_ids')
    if not isinstance(ids, list) or not ids or \
            not all(isinstance(i, int) and i > 0 for i in ids):
        return jsonify({'success': False,
                        'message': 'question_ids 必须为非空正整数数组'}), 400
    bank = {q.id: q for q in GaokaoQuestion.query.filter(
        GaokaoQuestion.id.in_(ids)).all()}
    missing = [i for i in ids if i not in bank]
    if missing:
        return jsonify({'success': False,
                        'message': f'内置题目不存在: {missing[:5]}'}), 404
    existing_copies = {q.gaokao_source_id: q for q in Question.query.filter(
        Question.gaokao_source_id.in_(ids),
        Question.is_builtin.is_(True)).all()}
    to_link = []
    for gid in ids:
        src = bank[gid]
        copy = existing_copies.get(gid)
        if not copy:
            payload = gaokao_import.question_payload(src)
            copy = Question(
                question_type=_QTYPE_MAP.get(src.qtype, 'short_answer'),
                content=payload['content'], options=payload['options'],
                answer=payload['answer'], score=payload['score'],
                analysis=payload['analysis'],
                background=payload['background'],
                is_builtin=True, gaokao_source_id=gid)
            db.session.add(copy)
            db.session.flush()
            existing_copies[gid] = copy
        to_link.append(copy.id)
    existing = {qid for (qid,) in db.session.query(ExamQuestion.question_id)
                .filter(ExamQuestion.exam_id == exam_id,
                        ExamQuestion.question_id.in_(to_link)).all()}
    fresh = [qid for qid in to_link if qid not in existing]
    added = 0
    if fresh:
        added = link_questions_to_exam_bulk(fresh, exam_id)
        resequence_exam(exam_id)
    db.session.commit()
    return jsonify({'success': True, 'added': added,
                    'message': f'已加入 {added} 题'})


@builtin_bank_bp.route('/teacher/builtin-bank/exams/<int:exam_id>/style',
                       methods=['POST'])
@teacher_edit_required
def teacher_builtin_bank_exam_style(exam_id):
    """保存试卷样式：标题/字体/字号/页眉页脚/对齐方式。"""
    teacher_id = _teacher_or_403()
    exam = _own_exam(exam_id, teacher_id)
    title = (request.form.get('title') or '').strip()
    if not title:
        flash('试卷标题不能为空', 'danger')
        return redirect(url_for('builtin_bank.teacher_builtin_bank'))
    exam.name = title[:100]
    font = (request.form.get('paper_font') or '宋体').strip()
    font_size = (request.form.get('paper_font_size') or '12pt').strip()
    align = (request.form.get('paper_align') or 'left').strip()
    font_style = (request.form.get('paper_font_style') or 'normal').strip()
    title_font = (request.form.get('paper_title_font') or font).strip()
    title_size = (request.form.get('paper_title_font_size') or '20pt').strip()
    title_style = (request.form.get('paper_title_font_style')
                   or 'bold').strip()
    title_align = (request.form.get('paper_title_align')
                   or 'center').strip()
    fonts = ('宋体', '黑体', '楷体', '仿宋', '微软雅黑')
    if font not in fonts:
        font = '宋体'
    if font_size not in ('10.5pt', '12pt', '14pt', '16pt'):
        font_size = '12pt'
    if align not in ('left', 'center', 'justify'):
        align = 'left'
    if font_style not in ('normal', 'bold', 'italic', 'bolditalic'):
        font_style = 'normal'
    if title_font not in fonts:
        title_font = font
    if title_size not in ('14pt', '16pt', '18pt', '20pt', '22pt',
                          '24pt', '28pt', '32pt'):
        title_size = '20pt'
    if title_style not in ('normal', 'bold', 'italic', 'bolditalic'):
        title_style = 'bold'
    if title_align not in ('left', 'center', 'right'):
        title_align = 'center'
    exam.paper_font = font
    exam.paper_font_size = font_size
    exam.paper_font_style = font_style
    exam.paper_header = (request.form.get('paper_header') or '').strip()[:200]
    exam.paper_footer = (request.form.get('paper_footer') or '').strip()[:200]
    exam.paper_align = align
    exam.paper_title_font = title_font
    exam.paper_title_font_size = title_size
    exam.paper_title_font_style = title_style
    exam.paper_title_align = title_align
    answers_raw = request.form.getlist('paper_show_answers')
    analysis_raw = request.form.getlist('paper_show_analysis')
    exam.paper_show_answers = (
        True if not answers_raw
        else answers_raw[-1].lower() in ('1', 'true', 'on', 'yes'))
    exam.paper_show_analysis = (
        True if not analysis_raw
        else analysis_raw[-1].lower() in ('1', 'true', 'on', 'yes'))
    db.session.commit()
    flash(f'试卷「{exam.name}」样式已保存', 'success')
    return redirect(url_for('builtin_bank.teacher_builtin_bank'))


@builtin_bank_bp.route('/teacher/builtin-bank/exams/<int:exam_id>/export')
@teacher_edit_required
def teacher_builtin_bank_export(exam_id):
    """导出试卷：HTML / Markdown 下载；PDF 由浏览器打印另存。"""
    from io import BytesIO
    from flask import send_file
    teacher_id = _teacher_or_403()
    exam = _own_exam(exam_id, teacher_id)
    from app.models import exam_questions_ordered
    questions = exam_questions_ordered(exam.id)
    fmt = request.args.get('fmt', 'html')
    if fmt not in ('html', 'md'):
        abort(400)
    content = gaokao_import.export_exam_paper(exam, questions, fmt)
    data = content.encode('utf-8')
    name = (exam.name or f'试卷{exam.id}').replace('/', '-').replace('\\', '-')
    if fmt == 'html':
        return send_file(BytesIO(data), as_attachment=True,
                         download_name=f'{name}.html',
                         mimetype='text/html; charset=utf-8')
    return send_file(BytesIO(data), as_attachment=True,
                     download_name=f'{name}.md',
                     mimetype='text/markdown; charset=utf-8')


@builtin_bank_bp.route('/teacher/builtin-bank/exams/<int:exam_id>/view')
@teacher_edit_required
def teacher_builtin_bank_view_exam(exam_id):
    """查看自己试卷的卷面（题目列表，含 KaTeX 渲染与打印样式）。"""
    teacher_id = _teacher_or_403()
    exam = _own_exam(exam_id, teacher_id)
    from app.models import exam_questions_ordered
    questions = exam_questions_ordered(exam.id)
    return render_template('builtin_bank_exam_view.html', exam=exam,
                           questions=questions)
