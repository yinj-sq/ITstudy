# -*- coding: utf-8 -*-
"""信息科技题库：离线产物按来源幂等导入，教师组卷直接引用 Question。"""

import base64
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
from html import escape
from pathlib import Path

from flask import current_app
from sqlalchemy import func, text

from app.extensions import db
from app.filters import sanitize_rich_text
from app.models import ItBankSubject, PythonFile, Question, Subject, SubQuestion, SystemConfig
from app.utils import _safe_join_under

_STATE_KEY = 'it_bank_import_state'
_IMPORT_VERSION_KEY = 'it_bank_import_version'
_CORRECTION_VERSION_KEY = 'it_bank_correction_version'
_GRANTS_KEY = 'it_bank_grants_configured'
_IMPORT_VERSION = '2'
# 随安装包发布的题库数据更正：只改仍为“已知错误值”的字段，避免覆盖
# 管理员后续通过题库管理做出的合法修改。升版时追加条目并递增版本。
_CORRECTION_VERSION = '2026-12-09-1'
_SOURCE_JSON = Path(__file__).resolve().parents[2] / 'builtin-it-tiku' / 'bank.json'
_BACKGROUND_PREFIX = '信息科技·'
_IMG = re.compile(r'@@IMG:([^@]+)@@')
_IMG_NAME = re.compile(r'[0-9a-f]{64}\.(?:png|jpe?g|gif|webp)')
_IMG_URL = '/static/question_img/builtin-it/'
_LOCK = threading.Lock()
_thread = None


def _config(key):
    row = db.session.get(SystemConfig, key)
    return row.value if row else None


def _needs_review():
    # 不把校对后的发布数据与早期试导入草稿混合，也不覆盖人工修改或既有卷面。
    return _config(_IMPORT_VERSION_KEY) == '1' and bank_query({}).with_entities(Question.id).first() is not None


def import_state():
    if _needs_review():
        return '待核对旧试导入'
    if _thread and _thread.is_alive():
        return 'importing'
    return _config(_STATE_KEY) or 'pending'


def _complete():
    return _config(_STATE_KEY) == 'done' and _config(_IMPORT_VERSION_KEY) == _IMPORT_VERSION


def bank_query(args):
    query = Question.query.filter(
        Question.is_builtin.is_(True), Question.background.startswith(_BACKGROUND_PREFIX)
    )
    qtype = (args.get('qtype') or '').strip()
    if qtype:
        query = query.filter_by(question_type=qtype)
    source = (args.get('source') or '').strip()
    if source:
        query = query.filter(
            Question.background.startswith(f'{_BACKGROUND_PREFIX}{source}·', autoescape=True)
        )
    keyword = (args.get('q') or '').strip()
    if keyword:
        query = query.filter(
            db.or_(
                Question.content.contains(keyword, autoescape=True),
                Question.options.contains(keyword, autoescape=True),
                Question.sub_questions.any(SubQuestion.content.contains(keyword, autoescape=True)),
            )
        )
    return query


def bank_counts():
    query = bank_query({})
    counts = dict(
        query.with_entities(Question.question_type, func.count())
        .group_by(Question.question_type)
        .all()
    )
    counts['questions'] = sum(counts.values())
    counts['subs'] = query.join(SubQuestion).count()
    return counts


def source_groups():
    part = func.split_part(Question.background, '·', 2)
    return [v for (v,) in bank_query({}).with_entities(part).distinct().order_by(part)]


def granted_subject_ids():
    return {r.subject_id for r in ItBankSubject.query.all()}


def set_grants(subject_ids):
    valid = {sid for (sid,) in db.session.query(Subject.id).filter(Subject.id.in_(subject_ids))}
    if valid != subject_ids:
        raise ValueError('所选学科不存在')
    ItBankSubject.query.delete()
    db.session.add_all([ItBankSubject(subject_id=sid) for sid in valid])
    SystemConfig.set(_GRANTS_KEY, '1')
    db.session.commit()


def teacher_can_use_bank(teacher_id):
    from app.services.resource_access import teacher_subject_ids

    return bool(teacher_id and teacher_subject_ids(teacher_id) & granted_subject_ids())


def _start(app):
    global _thread
    with _LOCK:
        if _needs_review() or (_thread and _thread.is_alive()):
            return False
        if not Path(_SOURCE_JSON).is_file():
            message = 'failed:缺少数据源 builtin-it-tiku/bank.json'
            if _config(_STATE_KEY) != message:
                SystemConfig.set(_STATE_KEY, message)
                db.session.commit()
            return False

        def worker():
            with app.app_context():
                try:
                    _run_import()
                except Exception:
                    app.logger.exception('信息科技题库导入失败')

        _thread = threading.Thread(target=worker, name='it-bank-import', daemon=True)
        _thread.start()
        return True


def schedule_import(app):
    if os.environ.get('ITSTUDY_SKIP_IT_BANK_IMPORT') != '1':
        try:
            apply_bank_corrections()
        except Exception:
            current_app.logger.exception('信息科技题库数据更正失败')
        if not _complete():
            _start(app)
        try:
            backfill_knowledge_points()
        except Exception:
            current_app.logger.exception('信息科技题库知识点标签补全失败')


def retry_import():
    return _start(current_app._get_current_object())


def apply_bank_corrections():
    """应用随包发布的定向数据更正（幂等，只在旧值未变时修改）。

    覆盖安装不会重跑题库导入（已存在同来源题直接跳过），已知错误答案
    必须靠这里修正。管理员若已手工改成其他值，不会被覆盖。
    """
    if _config(_CORRECTION_VERSION_KEY) == _CORRECTION_VERSION:
        return 0
    changed = 0

    q68 = Question.query.filter_by(
        background='信息科技·2025级综合分析·第68题').first()
    if q68:
        last = next((s for s in q68.sub_questions if s.order == 6), None)
        if last and last.answer == 'ABCD':
            last.answer = 'ACD'
            changed += 1

    sample = Question.query.filter_by(
        background='信息科技·2025级综合分析·样题').first()
    if sample:
        subs = sorted(sample.sub_questions, key=lambda s: s.order)
        old_scores = [3.0, 3.0, 3.0, 3.0, 4.0, 4.0]
        new_scores = [2.0, 2.0, 2.0, 9.0, 3.0, 2.0]
        if len(subs) == 6 and [s.score for s in subs] == old_scores:
            for sub, score in zip(subs, new_scores):
                sub.score = score
            sample.score = 20.0
            changed += 1

    SystemConfig.set(_CORRECTION_VERSION_KEY, _CORRECTION_VERSION)
    db.session.commit()
    if changed:
        current_app.logger.info('信息科技题库数据更正完成：%d 处', changed)
    return changed


_KP_VERSION_KEY = 'it_bank_kp_version'
_KP_VERSION = '1'


def backfill_knowledge_points():
    """为已导入的信息科技内置题补全通用知识点标签（幂等、带版本标记）。"""
    if _config(_KP_VERSION_KEY) == _KP_VERSION:
        return 0
    from app.services.kp_classifier import classify_knowledge_point
    changed = 0
    rows = bank_query({}).filter(
        db.or_(Question.knowledge_point.is_(None),
               Question.knowledge_point == '')).all()
    for q in rows:
        text = (q.content or '') + ' ' + (q.background or '') + ' ' + ' '.join(
            (s.content or '') for s in (q.sub_questions or []))
        kp = classify_knowledge_point(text)
        if kp:
            q.knowledge_point = kp
            changed += 1
    SystemConfig.set(_KP_VERSION_KEY, _KP_VERSION)
    db.session.commit()
    return changed


def _copy_asset(src, dest):
    if dest.is_file() and dest.read_bytes() == src.read_bytes():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as tmp:
        name = tmp.name
    try:
        shutil.copyfile(src, name)
        os.replace(name, dest)
    finally:
        Path(name).unlink(missing_ok=True)


def question_values(item, seen_images):
    root = Path(_SOURCE_JSON).parent

    def image(m):
        name = m[1]
        if not _IMG_NAME.fullmatch(name):
            raise ValueError(f'题图名称无效：{name}')
        if name not in seen_images:
            src = root / 'images' / name
            if hashlib.sha256(src.read_bytes()).hexdigest() != src.stem:
                raise ValueError(f'题图校验失败：{name}')
            _copy_asset(src, Path(current_app.static_folder) / 'question_img' / 'builtin-it' / name)
            seen_images.add(name)
        return _IMG_URL + name

    def media(value):
        return _IMG.sub(image, value) if value else value

    from app.services.kp_classifier import classify_knowledge_point
    content = media(item['content'])
    kp_text = classify_knowledge_point(
        (item.get('content') or '') + ' ' + (item.get('background') or '')
        + ' ' + ' '.join(str(s.get('content') or '') for s in item.get('subs', [])))
    fields = dict(
        question_type=item['kind'],
        content=content,
        options=media(item.get('options')),
        answer=item.get('answer'),
        score=item['score'],
        analysis=item.get('analysis'),
        background=item['background'],
        is_builtin=True,
        knowledge_point=kp_text or None,
    )
    subs = []
    for s in item.get('subs', []):
        subs.append(
            dict(
                question_type=s['kind'],
                order=s['no'],
                content=media(s['content']),
                options=media(s.get('options')),
                answer=s['answer'],
                score=s['score'],
            )
        )
    if subs:
        fields['score'] = sum(s['score'] for s in subs)
        fields['content'] += '<div class="it-bank-bg">' + media(item['background_html']) + '</div>'
    attachment = None
    if item.get('blank_scores'):
        fields['blank_scores'] = json.dumps(item['blank_scores'])
    if item['kind'] == 'python_fill':
        answers = item['python_answers']
        scores = item['blank_scores']
        if list(answers) != [str(i + 1) for i in range(len(scores))] or not all(
            isinstance(v, str) and v for v in answers.values()
        ):
            raise ValueError(f'{item["background"]}：空号与答案不一致')
        fields['python_answers'] = json.dumps(answers, ensure_ascii=False)
        parts = item['python_file'].split('/')
        if (
            len(parts) != 3
            or parts[0] != 'python'
            or not parts[1].isdigit()
            or parts[2] != item['file_name']
            or not parts[2].endswith('.py')
            or any(c in parts[2] for c in '\\/:')
        ):
            raise ValueError('Python 附件路径无效')
        src = root.joinpath(*parts)
        rel = '/'.join(['python_files', 'builtin-it', *parts[1:]])
        dest = Path(_safe_join_under(current_app.config['UPLOAD_FOLDER'], rel))
        _copy_asset(src, dest)
        attachment = dict(file_name=parts[2], file_path=rel)
    return fields, subs, attachment


def add_question(item, images):
    fields, subs, attachment = question_values(item, images)
    q = Question(**fields)
    q.sub_questions = [SubQuestion(**s) for s in subs]
    db.session.add(q)
    if attachment:
        db.session.flush()
        db.session.add(PythonFile(question_id=q.id, **attachment))
    return q


def _run_import():
    # 在同一事务中锁定检查、建题和完成标记。进程崩溃会释放锁并回滚，
    # 多个服务进程也不会重复导入；不会留下永久的 importing 标记。
    locked = db.session.execute(text('SELECT pg_try_advisory_xact_lock(621, 1209)')).scalar()
    if not locked or _complete() or _needs_review():
        db.session.rollback()
        return 0
    try:
        bank = json.loads(Path(_SOURCE_JSON).read_text(encoding='utf-8'))
        items = bank['questions']
        labels = [q['background'] for q in items]
        if (
            bank['meta']['version'] != 2
            or not labels
            or len(set(labels)) != len(items)
            or not all(k.startswith(_BACKGROUND_PREFIX) for k in labels)
        ):
            raise ValueError('题库版本或来源编号校验失败')
        existing = {k for (k,) in bank_query({}).with_entities(Question.background)}
        images = set()
        added = 0
        for item in items:
            if item['background'] not in existing:
                add_question(item, images)
                added += 1
        if not _config(_IMPORT_VERSION_KEY) and not _config(_GRANTS_KEY):
            subject = Subject.query.filter_by(name='信息科技').first()
            if subject and subject.id not in granted_subject_ids():
                db.session.add(ItBankSubject(subject_id=subject.id))
        SystemConfig.set(_IMPORT_VERSION_KEY, _IMPORT_VERSION)
        SystemConfig.set(_STATE_KEY, 'done')
        db.session.commit()
        try:
            apply_bank_corrections()
        except Exception:
            current_app.logger.exception('信息科技题库数据更正失败')
        current_app.logger.info('信息科技题库导入完成，新增 %d 题', added)
        try:
            from app.services import it_mock_exams
            it_mock_exams.run_seed()
        except Exception:
            current_app.logger.exception('信息科技模拟卷种子创建失败')
        return added
    except Exception as exc:
        db.session.rollback()
        SystemConfig.set(
            _STATE_KEY,
            'failed:'
            + (str(exc)[:150] if isinstance(exc, (ValueError, OSError)) else '请查看应用日志'),
        )
        db.session.commit()
        raise


def export_exam_paper(exam, questions, fmt, show_answers=None,
                      show_analysis=None):
    """下载卷面携带本题库插图；答案开关同时控制主观题、子题和 Python 空位。

    show_answers/show_analysis 为 None 时沿用试卷自身的卷面设置；传入布尔值
    表示本次导出临时覆盖（教师可按需导出学生卷或教师卷）。
    """
    if fmt not in ('html', 'md'):
        raise ValueError('不支持的导出格式')
    answers = (exam.paper_show_answers is not False
               if show_answers is None else bool(show_answers))
    analysis = (exam.paper_show_analysis is not False
                if show_analysis is None else bool(show_analysis))
    cache = {}

    def figure(m):
        name = m[1]
        if not _IMG_NAME.fullmatch(name):
            return m[0]
        if name not in cache:
            raw = (
                Path(current_app.static_folder) / 'question_img' / 'builtin-it' / name
            ).read_bytes()
            mime = name.rsplit('.', 1)[1].replace('jpg', 'jpeg')
            cache[name] = f'data:image/{mime};base64,' + base64.b64encode(raw).decode('ascii')
        return 'src="' + cache[name] + '"'

    def rich(value):
        return re.sub(
            r'src="/static/question_img/builtin-it/([^"/]+)"',
            figure,
            str(sanitize_rich_text(value)),
        )

    lines = []
    title = escape(exam.name or '试卷')
    if fmt == 'html':
        lines.extend(
            [
                '<!DOCTYPE html><html lang="zh-CN"><meta charset="utf-8">',
                f'<title>{title}</title><style>body{{max-width:54rem;margin:auto}}img{{max-width:100%}}</style>',
                f'<h1>{title}</h1>',
            ]
        )
    else:
        lines.append('# ' + title)
    lines.append(f'共 {len(questions)} 题 · 满分 {sum(q.score for q, _ in questions):g}')
    for q, seq in questions:
        label = f'第 {seq} 题（{q.score:g} 分）'
        lines.extend([f'<h2>{label}</h2>' if fmt == 'html' else '## ' + label, rich(q.content)])
        for row in [q, *sorted(q.sub_questions, key=lambda s: s.order)]:
            if row is not q:
                lines.append(f'（{row.order}）' + rich(row.content))
            if row.options:
                lines.extend(rich(v) for v in row.sorted_options.split('|'))
            if answers and row.answer:
                lines.append('答案：' + escape(row.answer))
        if answers and q.question_type == 'python_fill':
            lines.extend(f'第 {k} 空：{escape(v)}' for k, v in q.python_answers_dict.items())
        if analysis and q.analysis:
            lines.append('解析：' + rich(q.analysis))
    if fmt == 'md':
        return '\n\n'.join(lines)
    return (
        '\n'.join(
            '<div>' + line + '</div>' if not line.startswith(('<!', '<title', '<h')) else line
            for line in lines
        )
        + '</html>'
    )
