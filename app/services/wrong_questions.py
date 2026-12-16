# -*- coding: utf-8 -*-
"""错题本聚合与错题重练（2026-12-16）。

- collect_wrong_items：从学生最近成绩里聚合答错/未得满分的题目与综合题
  小题（仅已公布结果的试卷；人工批改尚未完成的开放题不计入错题），
  给出错误次数、最近一次作答结果与所属试卷。
- resolve_redo_item：按 key（q_<id> / sub_<id>）校验归属（该题必须属于
  学生本人有成绩且已公布结果的试卷）后返回题面对象，防越权读取题库。
- grade_redo_item：复用考试判分 auto_score 即时判分（不落库、不写成绩）。
"""
import json
from datetime import datetime, timedelta

from app.extensions import db
from app.models import (Exam, ExamQuestion, Question, Result, ReviewItem,
                        SubQuestion, exam_questions_flat)
from app.services.kp_analytics import kp_names_for_question

_MAX_RESULTS = 100


def _load_dict(text):
    try:
        data = json.loads(text) if text else {}
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _to_float(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_pending_manual(manual_scores, key):
    """开放式题人工批改未完成：当前 0 分只是暂记，不计入错题。"""
    info = manual_scores.get(key) if isinstance(manual_scores, dict) else None
    if not isinstance(info, dict):
        return False
    if info.get('auto_graded'):
        return False
    return info.get('manual_score') is None


def _exam_questions_cached(exam_id, cache):
    if exam_id in cache:
        return cache[exam_id]
    questions = exam_questions_flat(exam_id)
    comp_ids = [q.id for q in questions if q.question_type == 'comprehensive']
    if comp_ids:
        subs = SubQuestion.query.filter(
            SubQuestion.question_id.in_(comp_ids)).order_by(
                SubQuestion.order).all()
        by_q = {}
        for s in subs:
            by_q.setdefault(s.question_id, []).append(s)
        from sqlalchemy.orm.attributes import set_committed_value
        for q in questions:
            if q.question_type == 'comprehensive':
                set_committed_value(q, 'sub_questions', by_q.get(q.id, []))
    cache[exam_id] = questions
    return questions


def _record_wrong(items, item_key, kind, question, sub, max_score, score,
                  result, exam, kp_cache=None):
    now = result.submit_time
    exam_name = exam.name if exam else ''
    entry = items.get(item_key)
    if entry is None:
        obj = sub if kind == 'sub' else question
        items[item_key] = {
            'key': item_key,
            'kind': kind,
            'question_id': question.id,
            'sub_id': sub.id if sub is not None else None,
            'question_type': obj.question_type,
            'content': obj.content or '',
            'options': obj.options or '',
            'image_url': getattr(obj, 'image_url', '') or '',
            'max_score': max_score,
            'last_score': score,
            'wrong_count': 1,
            'last_wrong_time': now,
            'last_result_id': result.id,
            'exam_name': exam_name,
            'exam_names': [exam_name] if exam_name else [],
            'analysis': (question.analysis or '') if question else '',
            'answer': obj.answer or '',
            'kp_names': kp_names_for_question(question, kp_cache)
            if question is not None else [],
        }
        return
    entry['wrong_count'] += 1
    if now and (entry['last_wrong_time'] is None
                or now > entry['last_wrong_time']):
        entry['last_wrong_time'] = now
        entry['last_result_id'] = result.id
        entry['last_score'] = score
        entry['exam_name'] = exam_name
    if exam_name and exam_name not in entry['exam_names']:
        entry['exam_names'].append(exam_name)


def collect_wrong_items(student_id, limit_results=_MAX_RESULTS):
    if not student_id:
        return []
    results = (Result.query.filter_by(student_id=student_id)
               .order_by(Result.submit_time.desc())
               .limit(limit_results).all())
    if not results:
        return []
    exam_ids = {r.exam_id for r in results if r.exam_id}
    exams = {e.id: e for e in Exam.query.filter(Exam.id.in_(exam_ids)).all()}
    visible_exam_ids = {eid for eid, e in exams.items()
                        if getattr(e, 'allow_view_results', True)}
    cache = {}
    kp_cache = {}
    items = {}
    for r in results:
        if r.exam_id not in visible_exam_ids:
            continue
        exam = exams.get(r.exam_id)
        scores = _load_dict(r.scores)
        manual = _load_dict(r.manual_scores)
        for question in _exam_questions_cached(r.exam_id, cache):
            if question.question_type == 'comprehensive':
                for sub in question.sub_questions or []:
                    key = f'sub_{sub.id}'
                    max_score = _to_float(sub.score)
                    if max_score <= 0 or _is_pending_manual(manual, key):
                        continue
                    score = _to_float(scores.get(key, 0))
                    if score >= max_score:
                        continue
                    _record_wrong(items, key, 'sub', question, sub,
                                  max_score, score, r, exam, kp_cache)
                continue
            score_key = str(question.id)
            max_score = _to_float(question.score)
            if max_score <= 0 or _is_pending_manual(manual, score_key):
                continue
            score = _to_float(scores.get(score_key, 0))
            if score >= max_score:
                continue
            _record_wrong(items, f'q_{question.id}', 'question', question,
                          None, max_score, score, r, exam, kp_cache)
    out = list(items.values())
    out.sort(key=lambda it: it['last_wrong_time'] or datetime.min,
             reverse=True)
    return out


def _parse_key(item_key):
    if not isinstance(item_key, str):
        return None
    if item_key.startswith('q_') and item_key[2:].isdigit():
        return 'question', int(item_key[2:])
    if item_key.startswith('sub_') and item_key[4:].isdigit():
        return 'sub', int(item_key[4:])
    return None


def resolve_redo_item(student_id, item_key):
    """校验归属并返回可重练题目（不属于本人可见成绩的题一律 None）。"""
    parsed = _parse_key(item_key)
    if not parsed or not student_id:
        return None
    kind, target_id = parsed
    rows = (db.session.query(Result.exam_id)
            .join(Exam, Exam.id == Result.exam_id)
            .filter(Result.student_id == student_id,
                    Exam.allow_view_results.is_(True))
            .distinct().all())
    exam_ids = {row[0] for row in rows if row[0]}
    if not exam_ids:
        return None
    if kind == 'question':
        q = db.session.get(Question, target_id)
        if not q or q.question_type == 'comprehensive':
            return None
        linked = db.session.query(ExamQuestion.id).filter(
            ExamQuestion.exam_id.in_(exam_ids),
            ExamQuestion.question_id == q.id).first()
        if not linked:
            return None
        return {
            'key': item_key, 'kind': 'question',
            'question': q, 'sub': None, 'obj': q, 'parent': q,
            'question_type': q.question_type,
            'max_score': _to_float(q.score),
            'content': q.content or '',
            'image_url': q.image_url or '',
            'answer': q.answer or '',
            'analysis': q.analysis or '',
            'kp_names': kp_names_for_question(q),
        }
    sub = db.session.get(SubQuestion, target_id)
    if not sub:
        return None
    parent = db.session.get(Question, sub.question_id)
    if not parent:
        return None
    linked = db.session.query(ExamQuestion.id).filter(
        ExamQuestion.exam_id.in_(exam_ids),
        ExamQuestion.question_id == parent.id).first()
    if not linked:
        return None
    return {
        'key': item_key, 'kind': 'sub',
        'question': parent, 'sub': sub, 'obj': sub, 'parent': parent,
        'question_type': sub.question_type,
        'max_score': _to_float(sub.score),
        'content': sub.content or '',
        'image_url': sub.image_url or '',
        'answer': sub.answer or '',
        'analysis': parent.analysis or '',
        'kp_names': kp_names_for_question(parent),
    }


def grade_redo_item(item, user_answer):
    """即时判分（复用 auto_score）。返回 (score_or_None, is_correct)。

    score 为 None 表示开放式作答需教师批改（无法自动判定对错）。
    python_fill 不在此处判分（由视图提示去在线测试中作答）。
    """
    from app.services.scoring_service import auto_score
    obj = item['obj']
    if item['question_type'] == 'python_fill':
        return None, False
    if user_answer is None:
        user_answer = ''
    score = auto_score(obj, user_answer)
    if score is None:
        return None, False
    max_score = _to_float(item['max_score'])
    return score, bool(max_score > 0 and _to_float(score) >= max_score)


def _review_interval_days(wrong_count):
    """错题复习间隔（天）：错 1 次 → 1 天；2 次 → 3 天；3 次及以上 → 7 天。"""
    if wrong_count <= 1:
        return 1
    if wrong_count == 2:
        return 3
    return 7


def due_review_items(items, now=None, limit=5):
    """今日待复习错题：距最近一次做错已超过对应间隔的条目（最久远的优先）。"""
    now = now or datetime.now()
    due = []
    for it in items or []:
        last = it.get('last_wrong_time')
        if not last:
            continue
        elapsed_days = (now - last).total_seconds() / 86400.0
        if elapsed_days >= _review_interval_days(int(it.get('wrong_count') or 1)):
            due.append(it)
    due.sort(key=lambda it: it.get('last_wrong_time') or datetime.min)
    return due[:limit]


def _review_next_time(last_wrong_time, interval_days):
    if not last_wrong_time:
        return None
    return last_wrong_time + timedelta(days=max(1, int(interval_days or 1)))


def sync_review_items(student_id, items=None, now=None):
    """把错题聚合结果同步为 review_item 持久化复习计划。

    返回 {item_key: ReviewItem}。错题错误次数/最近做错时间变化时按 1/3/7
    天间隔重算下次复习时间；已不再属于错题的旧行会被清理。
    """
    if not student_id:
        return {}
    if items is None:
        items = collect_wrong_items(student_id)
    existing = {r.item_key: r for r in ReviewItem.query.filter_by(
        student_id=student_id).all()}
    current_keys = set()
    for it in items or []:
        key = it.get('key')
        if not key:
            continue
        current_keys.add(key)
        wc = int(it.get('wrong_count') or 1)
        last = it.get('last_wrong_time')
        row = existing.get(key)
        interval = _review_interval_days(wc)
        if row is None:
            row = ReviewItem(
                student_id=student_id, item_key=key,
                kind=it.get('kind') or 'question',
                question_id=it.get('question_id'),
                sub_id=it.get('sub_id'),
                wrong_count=wc, interval_days=interval,
                last_wrong_time=last,
                next_review_at=_review_next_time(last, interval))
            db.session.add(row)
            existing[key] = row
        else:
            if wc != int(row.wrong_count or 0) or last != row.last_wrong_time:
                row.wrong_count = wc
                row.interval_days = interval
                row.last_wrong_time = last
                row.next_review_at = _review_next_time(last, interval)
                row.kind = it.get('kind') or row.kind
                row.question_id = it.get('question_id')
                row.sub_id = it.get('sub_id')
            if row.next_review_at is None:
                row.next_review_at = _review_next_time(
                    row.last_wrong_time or last, row.interval_days or interval)
    for key, row in list(existing.items()):
        if key not in current_keys:
            db.session.delete(row)
            existing.pop(key, None)
    db.session.commit()
    return existing


def sync_and_due_review_items(student_id, items=None, now=None, limit=5):
    """同步持久化复习计划并返回今日到期错题列表（并回填计划字段到 items）。"""
    now = now or datetime.now()
    items = items if items is not None else collect_wrong_items(student_id)
    review_map = sync_review_items(student_id, items, now=now)
    for it in items or []:
        row = review_map.get(it.get('key'))
        if row is not None:
            it['next_review_at'] = row.next_review_at
            it['last_reviewed_at'] = row.last_reviewed_at
            it['review_interval_days'] = row.interval_days
    due = []
    for it in items or []:
        row = review_map.get(it.get('key'))
        if row is not None and row.next_review_at is not None \
                and row.next_review_at <= now:
            due.append(it)
    due.sort(key=lambda it: (it.get('next_review_at') or datetime.min,
                             it.get('last_wrong_time') or datetime.min))
    return due[:limit], review_map


def record_review_result(student_id, item_key, is_correct, now=None):
    """记录一次错题重练结果并推进复习计划（正确拉长间隔，错误重置为 1 天）。"""
    if not student_id or not item_key:
        return None
    now = now or datetime.now()
    row = ReviewItem.query.filter_by(
        student_id=student_id, item_key=item_key).first()
    if row is None:
        sync_review_items(student_id)
        row = ReviewItem.query.filter_by(
            student_id=student_id, item_key=item_key).first()
    if row is None:
        return None
    row.last_reviewed_at = now
    if is_correct:
        cur = int(row.interval_days or 1)
        if cur <= 1:
            new_interval = 3
        elif cur <= 3:
            new_interval = 7
        else:
            new_interval = 14
        row.interval_days = new_interval
        row.next_review_at = now + timedelta(days=new_interval)
    else:
        row.interval_days = 1
        row.next_review_at = now + timedelta(days=1)
    db.session.commit()
    return row
