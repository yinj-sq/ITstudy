# -*- coding: utf-8 -*-
"""知识点掌握度分析（v1：基于内置高考数学题库的知识点标注，2026-12-16）。

数据链路：Question.gaokao_source_id → GaokaoQuestionKp → GaokaoKp。
只统计学生本人已公布成绩（Exam.allow_view_results=True）试卷中、带知识点
标注的题目；优先取题目主考点（is_primary），无主考点时取全部关联考点；
人工批改尚未完成的开放题不计入。

分值为分段得分（填空题部分得分按比例计入），得分率 = 得分和 / 满分和。
"""
import json
from datetime import datetime

from app.models import (Exam, GaokaoKp, GaokaoQuestionKp, Result,
                        exam_questions_flat)

_WEAK_THRESHOLD = 0.6
_EWMA_ALPHA = 0.35
# BKT（贝叶斯知识追踪）基础参数：初始掌握概率、学习迁移率、失误率、猜测率
_BKT_P_INIT = 0.15
_BKT_P_LEARN = 0.2
_BKT_P_SLIP = 0.1
_BKT_P_GUESS = 0.25
_BKT_SUCCESS_RATIO = 0.6


def _load_dict(text):
    try:
        data = json.loads(text) if text else {}
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _pending_manual(manual, key):
    info = manual.get(key) if isinstance(manual, dict) else None
    if not isinstance(info, dict):
        return False
    if info.get('auto_graded'):
        return False
    return info.get('manual_score') is None


def _kp_map_for_sources(source_ids):
    """gaokao 题源 id → [(kp_id, weight, is_primary), ...]"""
    ids = {int(i) for i in source_ids if i}
    if not ids:
        return {}
    rows = GaokaoQuestionKp.query.filter(
        GaokaoQuestionKp.question_id.in_(ids)).all()
    out = {}
    for r in rows:
        out.setdefault(r.question_id, []).append(
            (r.kp_id, float(r.weight or 1.0), bool(r.is_primary)))
    return out


def kp_names_for_question(question, cache=None):
    """返回某道题（Question 副本）的知识点名称列表（最多 3 个）。

    cache 为可选的 {source_id: [name, ...]} 字典，批量调用时传入复用。
    """
    source_id = getattr(question, 'gaokao_source_id', None)
    if not source_id:
        return []
    if cache is not None and source_id in cache:
        return list(cache[source_id])
    mapping = _kp_map_for_sources([source_id]).get(source_id, [])
    names = []
    if mapping:
        kp_ids = {kid for kid, _w, _p in mapping}
        kp_by_id = {k.id: k for k in GaokaoKp.query.filter(
            GaokaoKp.id.in_(kp_ids)).all()}
        ordered = sorted(mapping, key=lambda x: (not x[2], -x[1]))
        for kid, _w, _p in ordered:
            kp = kp_by_id.get(kid)
            if kp and kp.name not in names:
                names.append(kp.name)
            if len(names) >= 3:
                break
    if cache is not None:
        cache[source_id] = names
    return list(names)


def collect_kp_stats(student_id, limit_results=100):
    """学生知识点掌握统计（按得分率升序，最薄弱在前）。

    返回 list[dict]:
    {kp_id, name, path, level, attempted, score_sum, max_sum,
     score_rate(0~1), wrong_count, last_time}
    """
    if not student_id:
        return []
    results = (Result.query.filter_by(student_id=student_id)
               .order_by(Result.submit_time.desc())
               .limit(limit_results).all())
    if not results:
        return []
    exam_ids = {r.exam_id for r in results if r.exam_id}
    exams = {e.id: e for e in Exam.query.filter(Exam.id.in_(exam_ids)).all()}
    visible = {eid for eid, e in exams.items()
               if getattr(e, 'allow_view_results', True)}
    qcache = {}
    source_ids = set()
    for eid in visible:
        questions = exam_questions_flat(eid)
        qcache[eid] = questions
        for q in questions:
            sid = getattr(q, 'gaokao_source_id', None)
            if sid and q.question_type != 'comprehensive':
                source_ids.add(sid)
    if not source_ids:
        return []
    kp_map = _kp_map_for_sources(source_ids)

    stats = {}
    # 按作答时间正序计算 EWMA（指数加权移动平均）掌握度：近期表现权重更高
    chrono_results = sorted(
        results, key=lambda r: (r.submit_time or datetime.min, r.id or 0))
    for r in chrono_results:
        if r.exam_id not in visible:
            continue
        scores = _load_dict(r.scores)
        manual = _load_dict(r.manual_scores)
        for q in qcache.get(r.exam_id, []):
            src_id = getattr(q, 'gaokao_source_id', None)
            if not src_id or q.question_type == 'comprehensive':
                continue
            items = kp_map.get(src_id) or []
            if not items:
                continue
            key = str(q.id)
            max_score = float(q.score or 0)
            if max_score <= 0 or _pending_manual(manual, key):
                continue
            try:
                score = float(scores.get(key, 0) or 0)
            except (TypeError, ValueError):
                score = 0.0
            score = max(0.0, min(score, max_score))
            ratio = score / max_score
            # 掌握度只取主考点；无主考点标注时取全部关联考点
            chosen = [x for x in items if x[2]] or items
            for kp_id, _weight, _primary in chosen:
                st = stats.get(kp_id)
                if st is None:
                    st = stats[kp_id] = {
                        'kp_id': kp_id, 'name': '', 'path': '', 'level': 0,
                        'attempted': 0, 'score_sum': 0.0, 'max_sum': 0.0,
                        'wrong_count': 0, 'last_time': None, 'ewma': None,
                        'bkt': None,
                    }
                st['attempted'] += 1
                st['score_sum'] += score
                st['max_sum'] += max_score
                if st['ewma'] is None:
                    st['ewma'] = ratio
                else:
                    st['ewma'] = (_EWMA_ALPHA * ratio
                                  + (1 - _EWMA_ALPHA) * st['ewma'])
                # BKT 掌握概率：按正确/错误观测更新后验并加入学习迁移
                p = st['bkt'] if st['bkt'] is not None else _BKT_P_INIT
                if ratio >= _BKT_SUCCESS_RATIO:
                    denom = (p * (1 - _BKT_P_SLIP)
                             + (1 - p) * _BKT_P_GUESS)
                    p_obs = (p * (1 - _BKT_P_SLIP) / denom) if denom else p
                else:
                    denom = p * _BKT_P_SLIP + (1 - p) * (1 - _BKT_P_GUESS)
                    p_obs = (p * _BKT_P_SLIP / denom) if denom else p
                st['bkt'] = p_obs + (1 - p_obs) * _BKT_P_LEARN
                if score < max_score:
                    st['wrong_count'] += 1
                if r.submit_time and (st['last_time'] is None
                                      or r.submit_time > st['last_time']):
                    st['last_time'] = r.submit_time

    if not stats:
        return []
    kps = {k.id: k for k in GaokaoKp.query.filter(
        GaokaoKp.id.in_(list(stats.keys()))).all()}
    out = []
    for kp_id, st in stats.items():
        kp = kps.get(kp_id)
        if kp is None:
            continue
        st['name'] = kp.name
        st['path'] = kp.path
        st['level'] = kp.level
        st['score_rate'] = (st['score_sum'] / st['max_sum']) if st['max_sum'] else 0.0
        st['ewma_rate'] = st.pop('ewma', None) or 0.0
        st['bkt_mastery'] = st.pop('bkt', None) or 0.0
        out.append(st)
    out.sort(key=lambda s: (s['score_rate'], -s['attempted'], s['kp_id']))
    return out


def weak_knowledge_points(student_id, limit=3, threshold=_WEAK_THRESHOLD):
    """薄弱知识点（得分率低于阈值，按得分率升序取前 limit 个）。"""
    stats = collect_kp_stats(student_id, limit_results=15)
    weak = [s for s in stats if s['attempted'] >= 1
            and s['score_rate'] < threshold]
    return weak[:limit]


def collect_exam_kp_stats(exam_id):
    """单卷知识点聚合（教师/管理员视角）：各知识点作答学生数、平均得分率。

    口径与学生端 collect_kp_stats 一致（主考点优先、支持部分得分、排除
    待人工批改的开放题）；未使用高考题库知识点标注的试卷返回空列表。
    """
    if not exam_id:
        return []
    questions = exam_questions_flat(exam_id)
    source_ids = {getattr(q, 'gaokao_source_id', None) for q in questions
                  if getattr(q, 'gaokao_source_id', None)
                  and q.question_type != 'comprehensive'}
    source_ids.discard(None)
    if not source_ids:
        return []
    kp_map = _kp_map_for_sources(source_ids)
    results = Result.query.filter_by(exam_id=exam_id).all()
    if not results:
        return []
    stats = {}
    for r in results:
        scores = _load_dict(r.scores)
        manual = _load_dict(r.manual_scores)
        for q in questions:
            src_id = getattr(q, 'gaokao_source_id', None)
            if not src_id or q.question_type == 'comprehensive':
                continue
            items = kp_map.get(src_id) or []
            if not items:
                continue
            key = str(q.id)
            max_score = float(q.score or 0)
            if max_score <= 0 or _pending_manual(manual, key):
                continue
            try:
                score = float(scores.get(key, 0) or 0)
            except (TypeError, ValueError):
                score = 0.0
            score = max(0.0, min(score, max_score))
            chosen = [x for x in items if x[2]] or items
            for kp_id, _weight, _primary in chosen:
                st = stats.get(kp_id)
                if st is None:
                    st = stats[kp_id] = {
                        'kp_id': kp_id, 'name': '', 'path': '', 'level': 0,
                        'attempted': 0, 'score_sum': 0.0, 'max_sum': 0.0,
                        'wrong_count': 0, 'students': set(),
                    }
                st['attempted'] += 1
                st['score_sum'] += score
                st['max_sum'] += max_score
                if score < max_score:
                    st['wrong_count'] += 1
                if r.student_id:
                    st['students'].add(r.student_id)
    if not stats:
        return []
    kps = {k.id: k for k in GaokaoKp.query.filter(
        GaokaoKp.id.in_(list(stats.keys()))).all()}
    out = []
    for kp_id, st in stats.items():
        kp = kps.get(kp_id)
        if kp is None:
            continue
        st['name'] = kp.name
        st['path'] = kp.path
        st['level'] = kp.level
        st['student_count'] = len(st.pop('students'))
        st['score_rate'] = (st['score_sum'] / st['max_sum']) if st['max_sum'] else 0.0
        out.append(st)
    out.sort(key=lambda s: (s['score_rate'], -s['attempted'], s['kp_id']))
    return out
