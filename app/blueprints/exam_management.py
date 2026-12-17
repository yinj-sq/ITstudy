from flask import (Blueprint, abort, request, render_template, redirect,
                   url_for, flash, jsonify, session)
from flask import current_app
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from app.extensions import db
from app.models import Class, Exam, Result, Student
from app.decorators import admin_login_required, teacher_edit_required
from app.utils import get_subjects_cached, invalidate_exam_list_cache, json_body_or_empty
from app.services import exam_access
from app.services.resource_access import teacher_classes
from app.services.scoring_service import has_active_attempt

exam_mgmt_bp = Blueprint('exam_management', __name__, url_prefix='')


def _invalidate_exam_list_cache():
    # 委托 app.utils 的唯一实现（含 lookup:recent_exams）——此前本地实现
    # 漏删导航"最近试卷"下拉缓存，与 api.py 通道键集漂移
    invalidate_exam_list_cache()


@exam_mgmt_bp.route('/admin/exams', methods=['GET', 'POST'])
@admin_login_required
def admin_exams():
    """管理员试卷管理页面"""
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('试卷名称不能为空')
            return redirect(url_for('exam_management.admin_exams'))
        try:
            subject_id = request.form.get('subject_id', '').strip()
            exam_mode = request.form.get('exam_mode', 'exam')
            if exam_mode not in ('exam', 'practice'):
                exam_mode = 'exam'
            duration = request.form.get('duration', '').strip()
            # 考试模式时长必填；练习模式可留空（无倒计时）
            if exam_mode == 'exam' and not duration:
                flash('考试时长必填（分钟）')
                return redirect(url_for('exam_management.admin_exams'))
            if duration:
                try:
                    duration_int = int(duration)
                except (TypeError, ValueError):
                    flash('考试时长必须是整数分钟')
                    return redirect(url_for('exam_management.admin_exams'))
                if duration_int < 1:
                    flash('考试时长必须大于0分钟')
                    return redirect(url_for('exam_management.admin_exams'))
            else:
                duration_int = None
            # 试卷名称全局唯一（批量导入按卷命名也依赖此约定，防同名校验失败）
            if Exam.query.filter_by(name=name).first():
                flash('试卷名称已存在，请使用其他名称')
                return redirect(url_for('exam_management.admin_exams'))
            exam = Exam(name=name, is_active=True,
                        subject_id=int(subject_id) if subject_id else None,
                        duration=duration_int, exam_mode=exam_mode,
                        is_enabled=False)
            db.session.add(exam)
            db.session.commit()
            _invalidate_exam_list_cache()
            flash('试卷添加成功')
            current_app.logger.info(f"试卷添加成功: {name}")
        except IntegrityError:
            # 数据库唯一约束兜底：并发创建同名卷时给出友好提示而非 500
            db.session.rollback()
            flash('试卷名称已存在，请使用其他名称')
        except Exception as e:
            flash('添加试卷失败')
            current_app.logger.error(f"添加试卷失败: {str(e)}", exc_info=True)
        return redirect(url_for('exam_management.admin_exams'))
    from app.utils import paginate_query
    from sqlalchemy.orm import joinedload as _jl
    from app.services import exam_access as _exam_access
    pagination = paginate_query(
        Exam.query.options(_jl(Exam.subject)).order_by(Exam.create_time.desc()),
        default_per_page=20, max_per_page=100
    )
    subjects = get_subjects_cached()
    access_counts = _exam_access.access_counts_by_exam(
        [e.id for e in pagination.items])
    return render_template('admin_exams.html', exams=pagination.items,
                           subjects=subjects, pagination=pagination,
                           exam_access_counts=access_counts)


# ═══════════════════════════════════════════════════════════════
#  按班发卷 / 收卷（所有试卷通用：考试与练习）
# ═══════════════════════════════════════════════════════════════

def _deliver_rows(exam, classes):
    """按班收发状态行：学生数、已交人数、状态与可执行动作。"""
    class_ids = [c.id for c in classes]
    student_counts = dict(db.session.query(
        Student.class_id, func.count(Student.id)
    ).filter(Student.class_id.in_(class_ids)).group_by(
        Student.class_id).all()) if class_ids else {}
    submitted_counts = dict(db.session.query(
        Student.class_id, func.count(func.distinct(Result.student_id))
    ).join(Student, Student.id == Result.student_id).filter(
        Result.exam_id == exam.id,
        Student.class_id.in_(class_ids),
    ).group_by(Student.class_id).all()) if class_ids else {}
    access_by_class = exam_access.class_access_map(exam.id, class_ids)
    practice = exam_access.is_practice(exam)
    noun = '练习' if practice else '卷'
    rows = []
    for cls in classes:
        access = access_by_class.get(cls.id)
        released = bool(exam.is_enabled and not practice) or bool(
            access and access.released_at)
        collected = exam.is_collected or bool(access and access.collected_at)
        if exam.is_collected:
            status, badge = f'已收{noun}（管理员）', 'secondary'
        elif collected:
            status, badge = f'已收{noun}', 'warning'
        elif exam.is_enabled and not practice:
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
    return rows


def _safe_back_url(raw):
    """仅接受站内相对路径作为返回地址，防开放重定向。"""
    if isinstance(raw, str) and raw.startswith('/') and not raw.startswith('//'):
        return raw
    return ''


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/deliver')
@admin_login_required
def admin_exam_deliver(exam_id):
    """管理员：按班级发卷/收卷页面（全部班级）。"""
    exam = db.get_or_404(Exam, exam_id)
    classes = Class.query.order_by(Class.name).all()
    rows = _deliver_rows(exam, classes)
    return render_template(
        'exam_deliver.html', exam=exam, rows=rows,
        release_url='exam_management.admin_exam_release',
        collect_url='exam_management.admin_exam_collect',
        back_url=url_for('exam_management.admin_exams'),
        scope_note='按班发卷/收卷只对所选班级生效，其他班级不受影响；'
                   '页面中的全局开关仍对所有班级生效。')


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/release', methods=['POST'])
@admin_login_required
def admin_exam_release(exam_id):
    exam = db.get_or_404(Exam, exam_id)
    class_id = request.form.get('class_id', type=int)
    if not class_id or not db.session.get(Class, class_id):
        flash('班级不存在', 'danger')
        return redirect(url_for('exam_management.admin_exam_deliver',
                                exam_id=exam_id))
    ok, message = exam_access.release_class(exam, class_id, None)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('exam_management.admin_exam_deliver',
                            exam_id=exam_id))


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/collect', methods=['POST'])
@admin_login_required
def admin_exam_collect(exam_id):
    exam = db.get_or_404(Exam, exam_id)
    class_id = request.form.get('class_id', type=int)
    if not class_id or not db.session.get(Class, class_id):
        flash('班级不存在', 'danger')
        return redirect(url_for('exam_management.admin_exam_deliver',
                                exam_id=exam_id))
    ok, message = exam_access.collect_class(exam, class_id, None)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('exam_management.admin_exam_deliver',
                            exam_id=exam_id))


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/deliver')
@teacher_edit_required
def teacher_exam_deliver(exam_id):
    """教师：按任教班级发卷/收卷页面（通用入口，不限信息科技题库）。"""
    teacher_id = session.get('teacher_id')
    exam = db.get_or_404(Exam, exam_id)
    if not exam_access.teacher_can_manage_exam(teacher_id, exam):
        abort(403)
    classes = teacher_classes(teacher_id)
    rows = _deliver_rows(exam, classes)
    return render_template(
        'exam_deliver.html', exam=exam, rows=rows,
        release_url='exam_management.teacher_exam_release',
        collect_url='exam_management.teacher_exam_collect',
        back_url=_safe_back_url(request.args.get('back', '')),
        scope_note='按任教班级发卷/收卷只对本班生效，不会改变管理员全局开关。')


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/release', methods=['POST'])
@teacher_edit_required
def teacher_exam_release(exam_id):
    teacher_id = session.get('teacher_id')
    exam = db.get_or_404(Exam, exam_id)
    if not exam_access.teacher_can_manage_exam(teacher_id, exam):
        abort(403)
    class_id = request.form.get('class_id', type=int)
    if not exam_access.teacher_class_allowed(teacher_id, class_id):
        abort(403)
    ok, message = exam_access.release_class(exam, class_id, teacher_id)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('exam_management.teacher_exam_deliver',
                            exam_id=exam_id))


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/collect', methods=['POST'])
@teacher_edit_required
def teacher_exam_collect(exam_id):
    teacher_id = session.get('teacher_id')
    exam = db.get_or_404(Exam, exam_id)
    if not exam_access.teacher_can_manage_exam(teacher_id, exam):
        abort(403)
    class_id = request.form.get('class_id', type=int)
    if not exam_access.teacher_class_allowed(teacher_id, class_id):
        abort(403)
    ok, message = exam_access.collect_class(exam, class_id, teacher_id)
    flash(message, 'success' if ok else 'danger')
    return redirect(url_for('exam_management.teacher_exam_deliver',
                            exam_id=exam_id))



@exam_mgmt_bp.route('/admin/exams/edit/<int:exam_id>', methods=['GET', 'POST'])
@admin_login_required
def edit_exam(exam_id):
    """编辑试卷信息"""
    exam = db.get_or_404(Exam, exam_id)
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('试卷名称不能为空')
            return redirect(url_for('exam_management.edit_exam', exam_id=exam_id))
        # 改名重名校验（排除自身）
        dup = Exam.query.filter(Exam.name == name, Exam.id != exam_id).first()
        if dup:
            flash('试卷名称已存在，请使用其他名称')
            return redirect(url_for('exam_management.edit_exam', exam_id=exam_id))
        try:
            exam_mode = request.form.get('exam_mode', exam.exam_mode or 'exam')
            if exam_mode not in ('exam', 'practice'):
                exam_mode = exam.exam_mode or 'exam'
            duration = request.form.get('duration', '').strip()
            if duration:
                try:
                    duration_int = int(duration)
                except (TypeError, ValueError):
                    flash('考试时长必须是整数分钟')
                    return redirect(url_for('exam_management.edit_exam', exam_id=exam_id))
                if duration_int < 1:
                    flash('考试时长必须大于0分钟')
                    return redirect(url_for('exam_management.edit_exam', exam_id=exam_id))
            elif exam_mode == 'practice':
                duration_int = None
            else:
                # 考试模式留空 = 保持原值
                duration_int = exam.duration
                if duration_int is None:
                    flash('考试时长必填（分钟）')
                    return redirect(url_for('exam_management.edit_exam',
                                            exam_id=exam_id))
            # 在考保护：题目/提交/超时判定始终读取"当前 duration"，
            # 考试进行中改时长会立即改变所有在考学生的截止时间（调小=直接
            # 判超时、调大=静默加时）。存在未超时开考记录时禁止修改。
            if duration_int != exam.duration and has_active_attempt(exam):
                flash('考试进行中，不能修改考试时长；请等待交卷或先清理在考记录')
                return redirect(url_for('exam_management.edit_exam', exam_id=exam_id))
            exam.name = name
            exam.duration = duration_int
            exam.exam_mode = exam_mode
            db.session.commit()
            _invalidate_exam_list_cache()
            flash('试卷修改成功')
            current_app.logger.info(f"试卷修改成功: {exam_id} -> {name}, 时长={exam.duration}")
        except IntegrityError:
            # 数据库唯一约束兜底：并发改名撞名时友好提示
            db.session.rollback()
            flash('试卷名称已存在，请使用其他名称')
        except Exception as e:
            flash('修改试卷失败')
            current_app.logger.error(f"修改试卷失败: {str(e)}", exc_info=True)
        return redirect(url_for('exam_management.admin_exams'))
    return render_template('edit_exam.html', exam=exam)


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/edit', methods=['GET', 'POST'])
@teacher_edit_required
def teacher_exam_edit(exam_id):
    """教师编辑本人创建的试卷信息（名称/用途/时长，口径与管理员一致）。"""
    teacher_id = session.get('teacher_id')
    exam = _teacher_compose_exam_or_403(exam_id, teacher_id)
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('试卷名称不能为空')
            return redirect(url_for('exam_management.teacher_exam_edit',
                                    exam_id=exam_id))
        # 改名重名校验（排除自身）
        dup = Exam.query.filter(Exam.name == name, Exam.id != exam_id).first()
        if dup:
            flash('试卷名称已存在，请使用其他名称')
            return redirect(url_for('exam_management.teacher_exam_edit',
                                    exam_id=exam_id))
        try:
            exam_mode = request.form.get('exam_mode', exam.exam_mode or 'exam')
            if exam_mode not in ('exam', 'practice'):
                exam_mode = exam.exam_mode or 'exam'
            duration = request.form.get('duration', '').strip()
            if duration:
                try:
                    duration_int = int(duration)
                except (TypeError, ValueError):
                    flash('考试时长必须是整数分钟')
                    return redirect(url_for('exam_management.teacher_exam_edit',
                                            exam_id=exam_id))
                if duration_int < 1:
                    flash('考试时长必须大于0分钟')
                    return redirect(url_for('exam_management.teacher_exam_edit',
                                            exam_id=exam_id))
            elif exam_mode == 'practice':
                duration_int = None
            else:
                # 考试模式留空 = 保持原值
                duration_int = exam.duration
                if duration_int is None:
                    flash('考试时长必填（分钟）')
                    return redirect(url_for('exam_management.teacher_exam_edit',
                                            exam_id=exam_id))
            # 在考保护：考试进行中改时长会立即改变所有在考学生的截止时间
            if duration_int != exam.duration and has_active_attempt(exam):
                flash('考试进行中，不能修改考试时长；请等待交卷或先清理在考记录')
                return redirect(url_for('exam_management.teacher_exam_edit',
                                        exam_id=exam_id))
            exam.name = name
            exam.duration = duration_int
            exam.exam_mode = exam_mode
            db.session.commit()
            _invalidate_exam_list_cache()
            flash('试卷修改成功')
            current_app.logger.info(
                f"教师修改试卷成功: {exam_id} -> {name}, 时长={exam.duration}")
        except IntegrityError:
            db.session.rollback()
            flash('试卷名称已存在，请使用其他名称')
        except Exception as e:
            flash('修改试卷失败')
            current_app.logger.error(f"修改试卷失败: {str(e)}", exc_info=True)
        return redirect(url_for('questions.teacher_questions'))
    return render_template('edit_exam.html', exam=exam,
                           back_url=url_for('questions.teacher_questions'))


def _delete_exam_checked(exam):
    """删除试卷的公共实现（在考拦截 / 成绩检查 / 级联清理）。
    返回 (ok, msg)；失败路径自行回滚，不抛出。"""
    exam_id = exam.id
    try:
        # 前置检查先于任何破坏性语句：此前先执行关联清理 SQL 再检查成绩数，
        # 失败路径依赖 teardown 隐式回滚（易在改动中埋雷）
        # 在考拦截（与 API 版 api_exams.delete_exam 同口径）：存在"进行中"
        # （未超时）开考记录 = 考试进行中，删卷会使在考学生的提交通道失效。
        # 超时残留记录（弃考/断网超过 时长+宽限）不阻断——其提交通道已被
        # 服务端时长校验关闭，下方清理语句会一并删除
        from app.services.scoring_service import has_active_attempt
        if has_active_attempt(exam):
            return False, ('无法删除：该试卷有学生正在考试，请先收卷或等待交卷'
                           '（超时未交卷的弃考记录可用"清除超时开考记录"清理）')
        # 有成绩记录的试卷直接删除会触发外键 IntegrityError，
        # 提前检查并给出明确提示（需先清空成绩）
        result_count = Result.query.filter_by(exam_id=exam_id).count()
        if result_count > 0:
            return False, f'无法删除：该试卷已有 {result_count} 条成绩记录，请先删除成绩'
        # 题库/试卷解耦：删卷不再被题目阻碍（题目本体留在题库；
        # 关联行随删卷清理；来源卷引用置空——question.exam_id 仅溯源）
        from app.models import ExamAttempt, ExamQuestion, ExamClassAccess
        from sqlalchemy import text as _sql_text
        ExamClassAccess.query.filter_by(exam_id=exam_id).delete(
            synchronize_session=False)
        ExamQuestion.query.filter_by(exam_id=exam_id).delete(
            synchronize_session=False)
        db.session.execute(
            _sql_text('UPDATE question SET exam_id = NULL WHERE exam_id = :e'),
            {'e': exam_id})
        # 清理残留开考记录（瞬态数据）：上方在考拦截通过后"进行中"记录已空，
        # 此处删除的是超时残留，兜底并发窗口内的 FK 无级联 500
        ExamAttempt.query.filter(ExamAttempt.exam_id == exam_id).delete(
            synchronize_session=False)
        from app.models import AnswerBehavior as _AnswerBehavior
        _AnswerBehavior.query.filter_by(exam_id=exam_id).delete(
            synchronize_session=False)
        db.session.delete(exam)
        db.session.commit()
        _invalidate_exam_list_cache()
        return True, '试卷删除成功'
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"删除试卷失败: {str(e)}", exc_info=True)
        return False, '删除试卷失败'


@exam_mgmt_bp.route('/admin/exams/delete/<int:exam_id>', methods=['POST'])
@admin_login_required
def delete_exam(exam_id):
    """删除试卷"""
    exam = db.get_or_404(Exam, exam_id)
    ok, msg = _delete_exam_checked(exam)
    flash(msg, 'success' if ok else 'danger')
    if ok:
        current_app.logger.info(f"试卷删除成功: {exam.id} {exam.name}")
    return redirect(url_for('exam_management.admin_exams'))


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/clear-stale-attempts',
                    methods=['POST'])
@admin_login_required
def clear_stale_attempts(exam_id):
    """清除超时未交卷的开考记录（弃考补救入口，列表页按钮触发）。

    学生开考后弃考（关机/断网/关页）会留下开考记录：提交通道已被
    submit_exam 的时长强校验关闭，但记录本身让学生无法重进考试
    （重进重置计时=可借弃考重置倒计时的作弊通道）。本端点默认仅删除
    超过"时长+宽限"的残留记录，删除后学生可重新开考（相当于教师
    点名重考）；"进行中"（未超时）记录不受影响。

    force=1：清除该试卷**全部**开考记录。覆盖默认口径覆盖不到的死角：
    无时长试卷的开考记录没有超时判定（attempt_is_stale 恒为"未超时"），
    学生打开过考试页却从未交卷时该记录会永久锁死组卷/删卷，且"清超时"
    按钮对其恒报"没有可清除的"——管理员此前无任何补救出口（只能改库）。
    """
    exam = db.get_or_404(Exam, exam_id)
    from app.models import ExamAttempt
    from app.services.scoring_service import attempt_is_stale
    force = request.form.get('force', '') == '1'
    attempts = ExamAttempt.query.filter_by(exam_id=exam_id).all()
    if force:
        stale = list(attempts)
    else:
        stale = [a for a in attempts if attempt_is_stale(exam, a)]
    for a in stale:
        db.session.delete(a)
    db.session.commit()
    if stale:
        scope = '全部' if force else '超时未交卷的'
        if exam.is_collected:
            flash(f'已清除 {len(stale)} 条{scope}开考记录；'
                  '试卷当前已收卷，如需学生重考请先取消收卷')
        else:
            flash(f'已清除 {len(stale)} 条{scope}开考记录，'
                  '相关学生可重新参加该考试')
        current_app.logger.info(
            f"清除开考记录: exam_id={exam_id}, count={len(stale)}, force={force}")
    else:
        flash('没有可清除的超时开考记录（仅"超过时长+5分钟仍未交卷"的记录可清除；'
              '无时长试卷的残留记录需用"强制清除全部开考记录"）')
    return redirect(url_for('exam_management.admin_exams'))


@exam_mgmt_bp.route('/admin/exams/toggle/<int:exam_id>', methods=['POST'])
@admin_login_required
def toggle_exam_flag(exam_id):
    """切换试卷4个状态标志"""
    exam = db.get_or_404(Exam, exam_id)
    flag = request.form.get('flag', '')
    value = request.form.get('value', '') == 'true'
    if flag in ('is_visible', 'is_enabled', 'is_collected', 'allow_view_results'):
        if exam.exam_mode == 'practice' and flag == 'is_enabled':
            return jsonify({
                'success': False,
                'message': '练习卷按班级发练习，不支持全局启用'
            }), 400
        setattr(exam, flag, value)
        if flag == 'is_collected':
            from datetime import datetime
            exam.collected_at = datetime.now() if value else None
        # 成绩公布：向已有成绩的学生发送站内通知（每人取最新一条成绩链接）
        if flag == 'allow_view_results' and value:
            try:
                from app.services.notifications import add_notification
                latest_result = {}
                for sid, rid in db.session.query(
                        Result.student_id, Result.id).filter(
                            Result.exam_id == exam_id).all():
                    if sid and (sid not in latest_result or rid > latest_result[sid]):
                        latest_result[sid] = rid
                for sid, rid in list(latest_result.items())[:5000]:
                    add_notification('student', sid, 'grade',
                                     f'成绩已公布：{exam.name}',
                                     '点击查看成绩详情。', f'/result/{rid}')
            except Exception:
                current_app.logger.debug('成绩公布通知写入失败', exc_info=True)
        db.session.commit()
        _invalidate_exam_list_cache()
        # 按班收卷状态缓存失效：纪元递增让旧 key 全部失效
        from app.services import exam_access as _exam_access
        _exam_access.bump_collected_epoch(exam_id)
        # 收卷通知**不走 SSE**：学生端收卷检测已改为 5s 轮询
        # /exam/<id>/status（见 online_exam.html 的 startCollectionPolling——
        # 250 人考试下每人一条常驻 SSE 连接会占满 Waitress 48 线程池）。
        # 此处原有一句 `sse_bump(f'exam_collected_{exam_id}')`，注释宣称
        # 「在考学生收到 refresh 后立即自动交卷」，但全项目无任何订阅者
        # （grep /api/events 只有 classroom 一个活通道），是"后端推、前端
        # 无人听"的死通道，故于 2026-09-13 移除，避免误导后来者。
        return jsonify({'success': True})
    return jsonify({'success': False, 'message': '无效标志'}), 400


# ═══════════════════════════════════════════════════════════════
#  组卷（题库/试卷解耦）：从题库选题填充试卷
#  —— 总分 = 卷内各题分值汇总（exam_total_score 实时计算）；
#  —— 卷内自动按题型分组（单选→多选→判断→填空→简答→Python→综合），
#     组内按添加顺序，全局题号 1..N（exam_questions_ordered 统一生成）；
#  —— 已有成绩的试卷锁定编辑（防成绩口径漂移）。
# ═══════════════════════════════════════════════════════════════


def exam_compose_lock_message(exam_id):
    """试卷当前不允许改动题集/分值时返回原因，否则 None。

    组卷页之外，"带卷建题 / Excel 导入到卷 / 改题目归属到新卷 / 给综合题加小题"
    同样会改动试卷满分——都必须过同一把锁，否则已有成绩的卷满分被悄悄改掉。
    """
    exam = db.session.get(Exam, exam_id) if exam_id else None
    if not exam:
        return None
    from app.models import Result
    from app.services.scoring_service import has_active_attempt
    if db.session.query(Result.id).filter_by(exam_id=exam_id).first():
        return '该试卷已有成绩记录，组卷已锁定。如需调整请先删除该卷全部成绩'
    if exam.is_collected:
        return '试卷已收卷，组卷已锁定'
    # 在考锁定：学生作答中改题集/排序会使答题界面与成绩口径错位。
    # 按"存在未超时开考记录"判定——超时残留记录（弃考/断网超过
    # 时长+宽限）的提交通道已被 submit_exam 关闭，不会再产生成绩，
    # 不应永久锁死组卷（此前一个弃考学生即锁死整卷）
    if has_active_attempt(exam):
        return '该试卷有学生正在考试，组卷已锁定'
    return None


def _compose_guard(exam_id):
    """组卷编辑前置校验：返回 (exam, error_response)"""
    exam = db.get_or_404(Exam, exam_id)
    msg = exam_compose_lock_message(exam_id)
    if msg:
        return exam, (jsonify({'success': False, 'message': msg}), 409)
    return exam, None


def _compose_payload(exam):
    """组卷页/接口的统一数据：已选题（分组序+题号）+ 总分"""
    from app.models import exam_questions_ordered
    pairs = exam_questions_ordered(exam.id)
    total = 0.0
    questions = [{
        'id': q.id,
        'seq': seq,
        'question_type': q.question_type,
        'score': q.score,
        # 完整题干：组卷页右侧「试卷结构」需渲染 KaTeX 公式，
        # 截断 120 字符会切断 $...$ 公式（数学题无法阅读）
        'content': q.content or '',
    } for q, seq in pairs]
    total = round(sum(q.score or 0 for q, _ in pairs), 2)   # 就地汇总，省一次全量查询
    return {
        'exam_id': exam.id,
        'exam_name': exam.name,
        'questions': questions,
        'total_score': total,
        'question_count': len(questions),
    }


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/compose', methods=['GET'])
@admin_login_required
def exam_compose_page(exam_id):
    """组卷页面"""
    exam = db.get_or_404(Exam, exam_id)
    # locked 与后端写操作（_compose_guard → exam_compose_lock_message）同口径：
    # 还须包含「有学生正在考试」。此前只判「有成绩 or 已收卷」，在考时页面显示
    # 未锁定、可编辑，保存却一律 409，UI 与后端分叉。
    locked = bool(exam_compose_lock_message(exam_id))
    return render_template('admin_exam_compose.html', exam=exam, locked=locked,
                           edit_url=url_for('exam_management.edit_exam',
                                            exam_id=exam.id),
                           delete_url=url_for('exam_management.delete_exam',
                                              exam_id=exam.id))


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/compose/data', methods=['GET'])
@admin_login_required
def exam_compose_data(exam_id):
    """组卷数据：已选题 + 总分（页面轮询/保存后刷新用）"""
    exam = db.get_or_404(Exam, exam_id)
    return jsonify({'success': True, 'data': _compose_payload(exam)})


def _compose_add_impl(exam, data, allowed_question=None):
    """组卷选题入卷共用实现。allowed_question 非空时校验题目来源权限。"""
    exam_id = exam.id
    ids = data.get('question_ids')
    if not isinstance(ids, list) or not ids or \
            not all(isinstance(i, int) and i > 0 for i in ids):
        return jsonify({'success': False, 'message': 'question_ids 必须为非空正整数数组'}), 400
    from app.models import Question, ExamQuestion, resequence_exam
    # 去重已入卷的；校验存在性
    existing = {qid for (qid,) in db.session.query(ExamQuestion.question_id)
                .filter(ExamQuestion.exam_id == exam_id,
                        ExamQuestion.question_id.in_(ids)).all()}
    found = {q.id: q for q in Question.query.filter(Question.id.in_(ids)).all()}
    missing = [i for i in ids if i not in found]
    if missing:
        return jsonify({'success': False,
                        'message': f'题目不存在: {missing[:5]}'}), 404
    if allowed_question is not None:
        forbidden = [i for i in ids
                     if i in found and not allowed_question(found[i])]
        if forbidden:
            return jsonify({'success': False,
                            'message': '只能选择本人个人题库或管理员公共题库中的题目'}), 403
    added = 0
    to_link = []
    # 外链卷互斥（一次性预检，避免循环内逐题查询）：
    # 目标卷已有 link 题 → 只能继续加 link 题；目标卷已有普通题 → 拒加 link
    from app.models import ExamQuestion as _EQ
    has_link = (db.session.query(_EQ.id)
                .join(Question, Question.id == _EQ.question_id)
                .filter(_EQ.exam_id == exam_id,
                        Question.question_type == 'link').first())
    has_normal = (db.session.query(_EQ.id)
                  .join(Question, Question.id == _EQ.question_id)
                  .filter(_EQ.exam_id == exam_id,
                          Question.question_type != 'link').first())
    # 批次整体互斥：只在循环前看存量、循环内不更新时，批量提交
    # [普通题, 外链题] 会把两种题同时挂进同一卷（此后 is_link 判定失效、
    # 外链题在考试页永远 0 分）。先把本批次类型合并进判定。
    _batch_types = {found[qid].question_type for qid in ids
                    if qid in found and qid not in existing}
    if (has_link or 'link' in _batch_types) and \
            (has_normal or any(t != 'link' for t in _batch_types)):
        return jsonify({'success': False,
                        'message': '同一试卷不能同时包含外链题与普通题'}), 400
    # 实操题跨卷共享禁令：PythonAnswer 按（题,学生）建键，同一实操题入多卷
    # 会跨卷串答/追溯改分——python_fill/comprehensive 仅允许归属一套试卷
    from app.models import Question as _Q
    practical_other = {
        qid for (qid,) in db.session.query(_EQ.question_id)
        .join(_Q, _Q.id == _EQ.question_id)
        .filter(_EQ.exam_id != exam_id,
                _Q.question_type.in_(('python_fill', 'comprehensive')))
    }
    for qid in ids:
        if qid in existing:
            continue
        q = found[qid]
        if has_link and q.question_type != 'link':
            return jsonify({'success': False,
                            'message': '该试卷已为外链试卷，只能包含外链题'}), 400
        if q.question_type == 'link':
            if has_normal:
                return jsonify({'success': False,
                                'message': '该试卷已含普通题，不能加入外链题'}), 400
            if has_link:
                continue
        if q.question_type in ('python_fill', 'comprehensive')                 and qid in practical_other:
            return jsonify({'success': False,
                            'message': '实操题（Python填空/综合题）暂不支持多卷共享'
                                       '（答案按题-学生存储，跨卷会串答）；'
                                       '如需复用请在题库复制新题'}), 400
        to_link.append(qid)
    # 校验全部通过后一次性挂载（见 models.link_questions_to_exam_bulk：
    # 逐题挂载在数百题选题下产生数百次 SELECT/flush）
    from app.models import link_questions_to_exam_bulk
    added = link_questions_to_exam_bulk(to_link, exam_id)
    resequence_exam(exam_id)
    db.session.commit()
    _invalidate_exam_list_cache()
    return jsonify({'success': True, 'added': added,
                    'data': _compose_payload(exam)})


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/compose/add', methods=['POST'])
@admin_login_required
def exam_compose_add(exam_id):
    """选题入卷：body {question_ids: [id,...]}，追加到卷尾（保持传入顺序）"""
    exam, err = _compose_guard(exam_id)
    if err:
        return err
    return _compose_add_impl(exam, json_body_or_empty())


def _compose_remove_impl(exam, data):
    qid = data.get('question_id')
    if not isinstance(qid, int) or qid <= 0:
        return jsonify({'success': False, 'message': 'question_id 无效'}), 400
    from app.models import unlink_question_from_exam, resequence_exam
    removed = unlink_question_from_exam(qid, exam.id)
    if removed:
        resequence_exam(exam.id)
        db.session.commit()
        _invalidate_exam_list_cache()
    return jsonify({'success': True, 'removed': bool(removed),
                    'data': _compose_payload(exam)})


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/compose/remove', methods=['POST'])
@admin_login_required
def exam_compose_remove(exam_id):
    """移出题目：body {question_id}"""
    exam, err = _compose_guard(exam_id)
    if err:
        return err
    return _compose_remove_impl(exam, json_body_or_empty())


def _compose_reorder_impl(exam, data):
    exam_id = exam.id
    order = data.get('order')
    if not isinstance(order, list) or \
            not all(isinstance(i, int) and i > 0 for i in order):
        return jsonify({'success': False, 'message': 'order 必须为题号数组'}), 400
    from app.models import ExamQuestion, resequence_exam
    links = {lk.question_id: lk for lk in
             ExamQuestion.query.filter_by(exam_id=exam_id).all()}
    unknown = [i for i in order if i not in links]
    if unknown:
        return jsonify({'success': False,
                        'message': f'以下题目不在本卷: {unknown[:5]}'}), 400
    # 分组单调校验：order 的题型序列必须非降——展示排序以题型分组为最高
    # 优先级，跨组 order 写入的 position 会被覆盖（按钮"看似无效"）；
    # 手动排序仅允许组内调整，跨组序在此显式拒绝
    from app.models import Question as _Q, QUESTION_TYPE_ORDER
    type_of = dict(db.session.query(_Q.id, _Q.question_type)
                   .filter(_Q.id.in_(order)).all()) if order else {}
    _last_rank = -1
    for _qid in order:
        _rank = QUESTION_TYPE_ORDER.get(type_of.get(_qid), 8)
        if _rank < _last_rank:
            return jsonify({'success': False,
                            'message': '排序需保持题型分组顺序（仅支持组内调整）'}), 400
        _last_rank = _rank
    pos = 0
    for qid in order:
        pos += 1
        links[qid].position = pos
    # 未出现在 order 中的既有题保持相对次序追加在尾部
    for qid, link in sorted(links.items(), key=lambda kv: kv[1].position):
        if qid not in order:
            pos += 1
            link.position = pos
    resequence_exam(exam_id)
    db.session.commit()
    _invalidate_exam_list_cache()
    return jsonify({'success': True, 'data': _compose_payload(exam)})


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/compose/reorder', methods=['POST'])
@admin_login_required
def exam_compose_reorder(exam_id):
    """卷内排序：body {order: [question_id,...]}（全量顺序，组内保持相对次序；
    题型分组序由统一排序规则决定——此处调整的是"组内 position"）"""
    exam, err = _compose_guard(exam_id)
    if err:
        return err
    return _compose_reorder_impl(exam, json_body_or_empty())


# ── 教师端手动组卷：新建试卷 / 页面 / 数据接口 / 题库选择 ──

def _teacher_compose_exam_or_403(exam_id, teacher_id):
    exam = db.get_or_404(Exam, exam_id)
    if not teacher_id or exam.teacher_id != teacher_id:
        abort(403)
    return exam


def _teacher_compose_allowed_question(teacher_id):
    """教师手动组卷可选来源：本人个人题库 + 管理员公共题库（非内置且无归属）。"""
    return lambda q: (q.owner_teacher_id == teacher_id or
                      (q.owner_teacher_id is None and not q.is_builtin))


@exam_mgmt_bp.route('/teacher/exams/create', methods=['POST'])
@teacher_edit_required
def teacher_exam_create():
    """教师新建空白试卷，创建后进入手动组卷页面自行挑选试题。"""
    teacher_id = session.get('teacher_id')
    if not teacher_id:
        abort(403)
    name = (request.form.get('name') or '').strip()[:100]
    if not name:
        flash('试卷名称不能为空', 'warning')
        return redirect(url_for('questions.teacher_questions'))
    exam_mode = request.form.get('exam_mode', 'exam')
    if exam_mode not in ('exam', 'practice'):
        exam_mode = 'exam'
    duration = request.form.get('duration', type=int)
    if exam_mode == 'practice':
        duration = None
    elif not duration or duration < 1:
        duration = 60
    if Exam.query.filter_by(name=name).first():
        flash('试卷名称已存在，请使用其他名称', 'danger')
        return redirect(url_for('questions.teacher_questions'))
    from app.services.resource_access import teacher_subject_ids
    sids = sorted(teacher_subject_ids(teacher_id))
    subject_id = sids[0] if sids else None
    exam = Exam(name=name, subject_id=subject_id, teacher_id=teacher_id,
                is_active=True, is_visible=True, is_enabled=False,
                exam_mode=exam_mode, duration=duration,
                allow_view_results=False)
    try:
        db.session.add(exam)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        flash('试卷名称已存在，请使用其他名称', 'danger')
        return redirect(url_for('questions.teacher_questions'))
    _invalidate_exam_list_cache()
    flash(f'试卷「{exam.name}」已创建，请在下方从题库挑选试题', 'success')
    return redirect(url_for('exam_management.teacher_exam_compose',
                            exam_id=exam.id))


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/compose', methods=['GET'])
@teacher_edit_required
def teacher_exam_compose(exam_id):
    """教师手动组卷页面（仅本人创建的试卷）。"""
    teacher_id = session.get('teacher_id')
    exam = _teacher_compose_exam_or_403(exam_id, teacher_id)
    locked = bool(exam_compose_lock_message(exam_id))
    return render_template(
        'admin_exam_compose.html', exam=exam, locked=locked,
        compose_base_url=url_for('exam_management.teacher_exam_compose',
                                 exam_id=exam.id),
        bank_url=url_for('exam_management.teacher_compose_questions'),
        back_url=url_for('questions.teacher_questions'),
        back_label='返回我的题库',
        edit_url=url_for('exam_management.teacher_exam_edit',
                         exam_id=exam.id),
        delete_url=url_for('exam_management.teacher_exam_delete',
                           exam_id=exam.id),
        bank_source_filter=True,
        bank_scope_note='可选来源：我的个人题库 + 管理员公共题库。「管理员公共题库」指管理员在「题库管理」中创建、未归属任何教师且非内置的公共题目，所有教师均可选用；下方题库列表会标明每道题的来源。')


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/compose/data', methods=['GET'])
@teacher_edit_required
def teacher_exam_compose_data(exam_id):
    teacher_id = session.get('teacher_id')
    exam = _teacher_compose_exam_or_403(exam_id, teacher_id)
    return jsonify({'success': True, 'data': _compose_payload(exam)})


@exam_mgmt_bp.route('/teacher/compose/questions', methods=['GET'])
@teacher_edit_required
def teacher_compose_questions():
    """教师手动组卷题库列表：本人个人题库 + 管理员公共题库。"""
    teacher_id = session.get('teacher_id')
    if not teacher_id:
        abort(403)
    from sqlalchemy import or_, and_
    from app.models import Question, SubQuestion, ExamQuestion
    query = Question.query.filter(or_(
        Question.owner_teacher_id == teacher_id,
        and_(Question.owner_teacher_id.is_(None),
             Question.is_builtin.is_(False))))
    qtype = request.args.get('question_type')
    if qtype:
        query = query.filter_by(question_type=qtype)
    # 难度筛选（easy/medium/hard，阈值与自动组卷 difficulty_band 一致）
    band = (request.args.get('band') or '').strip()
    if band in ('easy', 'medium', 'hard'):
        if band == 'easy':
            query = query.filter(Question.difficulty >= 0.6)
        elif band == 'medium':
            query = query.filter(Question.difficulty >= 0.4,
                                 Question.difficulty < 0.6)
        else:
            query = query.filter(Question.difficulty < 0.4)
    # 知识点关键字筛选（knowledge_point 包含关键字，可逗号/顿号多标签）
    kp = (request.args.get('kp') or '').strip()
    if kp:
        query = query.filter(Question.knowledge_point.contains(
            kp, autoescape=True))
    source = (request.args.get('source') or '').strip()
    if source == 'personal':
        query = query.filter(Question.owner_teacher_id == teacher_id)
    elif source == 'admin_bank':
        query = query.filter(Question.owner_teacher_id.is_(None),
                             Question.is_builtin.is_(False))
    page = max(request.args.get('page', 1, type=int) or 1, 1)
    page_size = min(max(request.args.get('page_size', 20, type=int) or 20, 1), 100)
    total = query.count()
    total_pages = max((total + page_size - 1) // page_size, 1)
    questions = query.order_by(Question.id.desc()).offset(
        (page - 1) * page_size).limit(page_size).all()
    q_ids = [q.id for q in questions]
    sub_counts = {}
    if q_ids:
        sub_counts = dict(
            db.session.query(SubQuestion.question_id,
                             func.count(SubQuestion.id))
            .filter(SubQuestion.question_id.in_(q_ids))
            .group_by(SubQuestion.question_id).all())
    exam_ids_map = {}
    if q_ids:
        for qid, eid in db.session.query(
                ExamQuestion.question_id, ExamQuestion.exam_id
        ).filter(ExamQuestion.question_id.in_(q_ids)).all():
            exam_ids_map.setdefault(qid, []).append(eid)
    data = [{
        'id': q.id,
        'exam_id': q.exam_id,
        'exam_ids': exam_ids_map.get(q.id, []),
        'question_type': q.question_type,
        'content': q.content,
        'options': q.options,
        'answer': q.answer,
        'score': q.score,
        'difficulty': q.difficulty,
        'knowledge_point': q.knowledge_point,
        'image_url': q.image_url,
        'background': q.background,
        'created_at': q.created_at.strftime('%Y-%m-%d %H:%M:%S') if q.created_at else None,
        'sub_count': sub_counts.get(q.id, 0),
        'source': ('personal' if q.owner_teacher_id == teacher_id
                   else 'admin_bank'),
    } for q in questions]
    personal_total = Question.query.filter_by(
        owner_teacher_id=teacher_id).count()
    admin_public_total = Question.query.filter(
        Question.owner_teacher_id.is_(None),
        Question.is_builtin.is_(False)).count()
    return jsonify({'success': True, 'data': data, 'message': 'ok',
                    'total': total, 'page': page, 'page_size': page_size,
                    'total_pages': total_pages,
                    'source_counts': {'personal': personal_total,
                                      'admin_bank': admin_public_total}})


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/compose/add', methods=['POST'])
@teacher_edit_required
def teacher_exam_compose_add(exam_id):
    teacher_id = session.get('teacher_id')
    _teacher_compose_exam_or_403(exam_id, teacher_id)
    exam, err = _compose_guard(exam_id)
    if err:
        return err
    return _compose_add_impl(
        exam, json_body_or_empty(),
        allowed_question=_teacher_compose_allowed_question(teacher_id))


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/compose/remove', methods=['POST'])
@teacher_edit_required
def teacher_exam_compose_remove(exam_id):
    teacher_id = session.get('teacher_id')
    _teacher_compose_exam_or_403(exam_id, teacher_id)
    exam, err = _compose_guard(exam_id)
    if err:
        return err
    return _compose_remove_impl(exam, json_body_or_empty())


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/compose/reorder', methods=['POST'])
@teacher_edit_required
def teacher_exam_compose_reorder(exam_id):
    teacher_id = session.get('teacher_id')
    _teacher_compose_exam_or_403(exam_id, teacher_id)
    exam, err = _compose_guard(exam_id)
    if err:
        return err
    return _compose_reorder_impl(exam, json_body_or_empty())


# ═══════════════════════════════════════════════════════════════
#  试卷复制（复制元数据与题目顺序，不复制成绩）
# ═══════════════════════════════════════════════════════════════

_EXAM_COPY_FIELDS = (
    'subject_id', 'exam_mode', 'duration', 'allow_view_results',
    'paper_font', 'paper_font_size', 'paper_font_style', 'paper_header',
    'paper_footer', 'paper_align', 'paper_title_font',
    'paper_title_font_size', 'paper_title_font_style', 'paper_title_align',
    'paper_show_answers', 'paper_show_analysis',
)


def _unique_copy_name(base):
    base = (base or '试卷').strip()[:90] or '试卷'
    candidate = f'{base} - 副本'
    if not Exam.query.filter_by(name=candidate).first():
        return candidate
    for i in range(2, 500):
        candidate = f'{base} - 副本{i}'
        if not Exam.query.filter_by(name=candidate).first():
            return candidate
    import uuid as _uuid
    return f'{base[:80]} - 副本{_uuid.uuid4().hex[:6]}'


def _copy_exam(src, teacher_id=None):
    """复制试卷：题目复用原题本体（不复制题目副本），新卷默认未启用/未收卷。"""
    from app.models import (ExamQuestion, link_questions_to_exam_bulk,
                            resequence_exam)
    new_exam = Exam(name=_unique_copy_name(src.name), is_active=True,
                    is_visible=True, is_enabled=False, is_collected=False,
                    collected_at=None, teacher_id=teacher_id)
    for field in _EXAM_COPY_FIELDS:
        if hasattr(src, field):
            setattr(new_exam, field, getattr(src, field))
    db.session.add(new_exam)
    db.session.flush()
    qids = [row[0] for row in db.session.query(
        ExamQuestion.question_id).filter_by(exam_id=src.id).order_by(
            ExamQuestion.position, ExamQuestion.id).all()]
    if qids:
        link_questions_to_exam_bulk(qids, new_exam.id)
        db.session.flush()
        resequence_exam(new_exam.id)
    db.session.commit()
    _invalidate_exam_list_cache()
    return new_exam


@exam_mgmt_bp.route('/admin/exams/<int:exam_id>/copy', methods=['POST'])
@admin_login_required
def admin_exam_copy(exam_id):
    """管理员复制试卷为新卷（不复制成绩/班级收发状态）。"""
    exam = db.get_or_404(Exam, exam_id)
    new_exam = _copy_exam(exam, teacher_id=None)
    flash(f'已复制为新试卷「{new_exam.name}」（未启用，按需查看/发卷）', 'success')
    return redirect(url_for('exam_management.admin_exams'))


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/copy', methods=['POST'])
@teacher_edit_required
def teacher_exam_copy(exam_id):
    """教师复制可管理的试卷为新卷（本人创建或按学科共享）。"""
    teacher_id = session.get('teacher_id')
    exam = db.get_or_404(Exam, exam_id)
    if not exam_access.teacher_can_manage_exam(teacher_id, exam):
        abort(403)
    new_exam = _copy_exam(exam, teacher_id=teacher_id)
    flash(f'已复制为新试卷「{new_exam.name}」（未启用）', 'success')
    back = request.form.get('back', '')
    if isinstance(back, str) and back.startswith('/') and not back.startswith('//'):
        return redirect(back)
    return redirect(url_for('exam_management.teacher_exam_deliver',
                            exam_id=new_exam.id))


@exam_mgmt_bp.route('/teacher/exams/<int:exam_id>/delete', methods=['POST'])
@teacher_edit_required
def teacher_exam_delete(exam_id):
    """教师删除本人创建的试卷（口径与管理员一致：在考/有成绩拦截）。"""
    teacher_id = session.get('teacher_id')
    exam = _teacher_compose_exam_or_403(exam_id, teacher_id)
    ok, msg = _delete_exam_checked(exam)
    flash(msg, 'success' if ok else 'danger')
    return redirect(url_for('questions.teacher_questions'))


def _auto_compose_context(teacher_id=None):
    from app.models import GaokaoKp
    from app.services.auto_compose import (available_sources,
                                           available_generic_kps,
                                           source_counts)
    return {
        'source_options': available_sources(teacher_id),
        'source_counts': source_counts(teacher_id),
        'gaokao_kps': GaokaoKp.query.order_by(
            GaokaoKp.level, GaokaoKp.path).all(),
        'generic_kps': available_generic_kps(teacher_id),
        'back_url': (url_for('questions.teacher_questions') if teacher_id
                     else url_for('exam_management.admin_exams')),
        'form_action': (url_for('exam_management.teacher_auto_compose')
                        if teacher_id else
                        url_for('exam_management.admin_auto_compose')),
        'manual_compose_url': (url_for('questions.teacher_questions')
                               if teacher_id else
                               url_for('exam_management.admin_exams')),
        'manual_compose_hint': (
            '想自己挑选试题？返回「我的题库」点击「新建试卷（手动组卷）」，'
            '或点击任一试卷的「组卷」按钮，可从个人题库与管理员公共题库中逐题挑选、移除和排序。'
            if teacher_id else
            '想自己挑选试题？在「试卷管理」列表中点击对应试卷的「组卷」按钮，'
            '可从题库中逐题挑选、移除和排序。'),
        'manual_compose_label': ('前往我的题库手动组卷' if teacher_id
                                 else '前往试卷管理手动组卷'),
    }


def _handle_auto_compose(teacher_id=None):
    from app.services.auto_compose import compose_exam
    context = _auto_compose_context(teacher_id)
    if request.method == 'POST':
        name = (request.form.get('name') or '').strip()
        source = (request.form.get('source') or '').strip()
        counts = {
            'easy': request.form.get('easy_count', 0, type=int) or 0,
            'medium': request.form.get('medium_count', 0, type=int) or 0,
            'hard': request.form.get('hard_count', 0, type=int) or 0,
        }
        # 题型配额（可选）：任一题型数量 >0 即启用，总题量以题型配额之和为准
        type_quotas = {
            key: request.form.get(f'qt_{key}', 0, type=int) or 0
            for key in ('single', 'multiple', 'judge', 'fill',
                        'short_answer', 'python_fill')
        }
        target_kps = [f'k:{x}' for x in request.form.getlist('kp_ids')
                      if str(x).isdigit()]
        target_kps += [f'g:{x.strip()}' for x in
                       request.form.getlist('generic_kps') if x.strip()]
        cover_all = request.form.get('cover_all') == '1'
        subject_id = None
        if teacher_id:
            from app.services.resource_access import teacher_subject_ids
            sids = sorted(teacher_subject_ids(teacher_id))
            subject_id = sids[0] if sids else None
        ok, msg, exam, _report = compose_exam(
            name, source, counts, target_kps=target_kps,
            cover_all=cover_all, teacher_id=teacher_id,
            exam_mode=request.form.get('exam_mode', 'exam'),
            duration=request.form.get('duration', 60),
            subject_id=subject_id, type_quotas=type_quotas)
        flash(msg, 'success' if ok else 'danger')
        if ok and exam:
            _invalidate_exam_list_cache()
            if teacher_id:
                return redirect(url_for('questions.teacher_questions',
                                        exam_id=exam.id))
            return redirect(url_for('questions.admin_questions',
                                    exam_id=exam.id))
    return render_template('auto_compose.html', **context)


@exam_mgmt_bp.route('/admin/exams/auto_compose', methods=['GET', 'POST'])
@admin_login_required
def admin_auto_compose():
    """管理员按知识点覆盖度与难度配比自动组卷。"""
    return _handle_auto_compose(teacher_id=None)


@exam_mgmt_bp.route('/teacher/auto_compose', methods=['GET', 'POST'])
@teacher_edit_required
def teacher_auto_compose():
    """教师使用可用题库（个人/授权内置库）自动组卷。"""
    teacher_id = session.get('teacher_id')
    if not teacher_id:
        abort(403)
    return _handle_auto_compose(teacher_id=teacher_id)
