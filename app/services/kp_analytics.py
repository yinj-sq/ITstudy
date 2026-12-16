# -*- coding: utf-8 -*-
"""知识点掌握度分析（v2：高考题库知识点 + 通用知识点标签）。

数据链路：
- 高考题：Question.gaokao_source_id → GaokaoQuestionKp → GaokaoKp（主考点优先）
- 通用题：Question.knowledge_point（顿号/逗号分隔，如信息科技题库/教师个人题库）

只统计学生本人已公布成绩（Exam.allow_view_results=True）试卷中带知识点
标注的题目；人工批改尚未完成的开放题不计入。分值为分段得分，得分率 =
得分和 / 满分和；掌握度同时提供 EWMA（近期加权）与 BKT（贝叶斯知识追踪），
参数可由教师/管理员在知识点分析页调整（存 SystemConfig，带合法区间校验）。
"""
import json
from datetime import datetime

from app.models import (Exam, GaokaoKp, GaokaoQuestionKp, Result,
                        SystemConfig, exam_questions_flat)
from app.services.kp_classifier import split_knowledge_points

_WEAK_THRESHOLD = 0.6
_EWMA_ALPHA = 0.35
# BKT（贝叶斯知识追踪）基础参数：初始掌握概率、学习迁移率、失误率、猜测率
_BKT_P_INIT = 0.15
_BKT_P_LEARN = 0.2
_BKT_P_SLIP = 0.1
_BKT_P_GUESS = 0.25
_BKT_SUCCESS_RATIO = 0.6

_PARAM_KEYS = {
    'ewma_alpha': ('kp_ewma_alpha', _EWMA_ALPHA, 0.05, 0.95),
    'p_init': ('kp_bkt_p_init', _BKT_P_INIT, 0.01, 0.99),
    'p_learn': ('kp_bkt_p_learn', _BKT_P_LEARN, 0.01, 0.99),
    'p_slip': ('kp_bkt_p_slip', _BKT_P_SLIP, 0.01, 0.49),
    'p_guess': ('kp_bkt_p_guess', _BKT_P_GUESS, 0.01, 0.49),
    'success_ratio': ('kp_bkt_success_ratio', _BKT_SUCCESS_RATIO, 0.1, 1.0),
}


def get_mastery_params():
    """读取掌握度模型参数（SystemConfig 覆盖，非法值回退默认）。"""
    params = {}
    for name, (key, default, lo, hi) in _PARAM_KEYS.items():
        try:
            raw = SystemConfig.get(key, '')
            value = float(raw) if raw not in (None, '') else default
        except Exception:
            value = default
        if not (lo <= value <= hi):
            value = default
        params[name] = value
    return params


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

    优先高考题库知识点（主考点优先），否则读取通用知识点标签
    Question.knowledge_point。cache 为可选的 {source_id: [name, ...]} 字典。
    """
    names = []
    source_id = getattr(question, 'gaokao_source_id', None)
    if source_id:
        if cache is not None and source_id in cache:
            names = list(cache[source_id])
        else:
            mapping = _kp_map_for_sources([source_id]).get(source_id, [])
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
    if not names:
        names = split_knowledge_points(getattr(question, 'knowledge_point', ''),
                                       max_tags=3)
    return names[:3]


def _question_kp_targets(question, kp_map):
    """返回该题归属的知识点键列表：[(stats_key, kp_id, name, path, level)]。

    高考题优先主考点；无高考映射时回退通用知识点标签。
    """
    src_id = getattr(question, 'gaokao_source_id', None)
    if src_id:
        items = kp_map.get(src_id) or []
        if items:
            chosen = [x for x in items if x[2]] or items
            return [(('k', kid), kid, '', '', 0) for kid, _w, _p in chosen]
    names = split_knowledge_points(
        getattr(question, 'knowledge_point', ''), max_tags=6)
    return [(('g', name), f'g:{name}', name, '通用知识点', 0)
            for name in names]


def _init_stat(kp_id):
    return {
        'kp_id': kp_id, 'name': '', 'path': '', 'level': 0,
        'attempted': 0, 'score_sum': 0.0, 'max_sum': 0.0,
        'wrong_count': 0, 'last_time': None, 'ewma': None, 'bkt': None,
    }


def _update_mastery(st, ratio, score, max_score, params):
    st['attempted'] += 1
    st['score_sum'] += score
    st['max_sum'] += max_score
    if st['ewma'] is None:
        st['ewma'] = ratio
    else:
        alpha = params['ewma_alpha']
        st['ewma'] = alpha * ratio + (1 - alpha) * st['ewma']
    p = st['bkt'] if st['bkt'] is not None else params['p_init']
    slip = params['p_slip']
    guess = params['p_guess']
    if ratio >= params['success_ratio']:
        denom = p * (1 - slip) + (1 - p) * guess
        p_obs = (p * (1 - slip) / denom) if denom else p
    else:
        denom = p * slip + (1 - p) * (1 - guess)
        p_obs = (p * slip / denom) if denom else p
    st['bkt'] = p_obs + (1 - p_obs) * params['p_learn']
    if score < max_score:
        st['wrong_count'] += 1


def collect_kp_stats(student_id, limit_results=100):
    """学生知识点掌握统计（按得分率升序，最薄弱在前）。

    返回 list[dict]:
    {kp_id, name, path, level, attempted, score_sum, max_sum,
     score_rate(0~1), ewma_rate(0~1), bkt_mastery(0~1), wrong_count, last_time}
    """
    if not student_id:
        return []
    results = (Result.query.filter_by(student_id=student_id)
               .order_by(Result.submit_time.desc())
               .limit(limit_results).all())
    if not results:
        return []
    params = get_mastery_params()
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
    kp_map = _kp_map_for_sources(source_ids)

    stats = {}
    # 按作答时间正序计算 EWMA/BKT 掌握度：近期表现权重更高
    chrono_results = sorted(
        results, key=lambda r: (r.submit_time or datetime.min, r.id or 0))
    for r in chrono_results:
        if r.exam_id not in visible:
            continue
        scores = _load_dict(r.scores)
        manual = _load_dict(r.manual_scores)
        for q in qcache.get(r.exam_id, []):
            if q.question_type == 'comprehensive':
                continue
            key = str(q.id)
            max_score = float(q.score or 0)
            if max_score <= 0 or _pending_manual(manual, key):
                continue
            targets = _question_kp_targets(q, kp_map)
            if not targets:
                continue
            try:
                score = float(scores.get(key, 0) or 0)
            except (TypeError, ValueError):
                score = 0.0
            score = max(0.0, min(score, max_score))
            ratio = score / max_score
            for stats_key, kp_id, name, path, level in targets:
                st = stats.get(stats_key)
                if st is None:
                    st = stats[stats_key] = _init_stat(kp_id)
                    st['name'] = name
                    st['path'] = path
                    st['level'] = level
                _update_mastery(st, ratio, score, max_score, params)
                if r.submit_time and (st['last_time'] is None
                                      or r.submit_time > st['last_time']):
                    st['last_time'] = r.submit_time

    if not stats:
        return []
    gaokao_ids = [key[1] for key in stats if key[0] == 'k']
    kps = {}
    if gaokao_ids:
        kps = {k.id: k for k in GaokaoKp.query.filter(
            GaokaoKp.id.in_(gaokao_ids)).all()}
    out = []
    for stats_key, st in stats.items():
        if stats_key[0] == 'k':
            kp = kps.get(stats_key[1])
            if kp is None:
                continue
            st['name'] = kp.name
            st['path'] = kp.path
            st['level'] = kp.level
        st['score_rate'] = (st['score_sum'] / st['max_sum']) if st['max_sum'] else 0.0
        st['ewma_rate'] = st.pop('ewma', None) or 0.0
        st['bkt_mastery'] = st.pop('bkt', None) or 0.0
        out.append(st)
    out.sort(key=lambda s: (s['score_rate'], -s['attempted'], str(s['kp_id'])))
    return out


def weak_knowledge_points(student_id, limit=3, threshold=_WEAK_THRESHOLD):
    """薄弱知识点（得分率低于阈值，按得分率升序取前 limit 个）。"""
    stats = collect_kp_stats(student_id, limit_results=15)
    weak = [s for s in stats if s['attempted'] >= 1
            and s['score_rate'] < threshold]
    return weak[:limit]


def collect_exam_kp_stats(exam_id):
    """单卷知识点聚合（教师/管理员视角）：各知识点作答学生数、平均得分率。

    口径与学生端 collect_kp_stats 一致（高考主考点优先、支持通用知识点
    标签、支持部分得分、排除待人工批改的开放题）。
    """
    if not exam_id:
        return []
    questions = exam_questions_flat(exam_id)
    source_ids = {getattr(q, 'gaokao_source_id', None) for q in questions
                  if getattr(q, 'gaokao_source_id', None)
                  and q.question_type != 'comprehensive'}
    source_ids.discard(None)
    kp_map = _kp_map_for_sources(source_ids)
    if not any(_question_kp_targets(q, kp_map) for q in questions):
        return []
    results = Result.query.filter_by(exam_id=exam_id).all()
    if not results:
        return []
    stats = {}
    for r in results:
        scores = _load_dict(r.scores)
        manual = _load_dict(r.manual_scores)
        for q in questions:
            if q.question_type == 'comprehensive':
                continue
            key = str(q.id)
            max_score = float(q.score or 0)
            if max_score <= 0 or _pending_manual(manual, key):
                continue
            targets = _question_kp_targets(q, kp_map)
            if not targets:
                continue
            try:
                score = float(scores.get(key, 0) or 0)
            except (TypeError, ValueError):
                score = 0.0
            score = max(0.0, min(score, max_score))
            for stats_key, kp_id, name, path, level in targets:
                st = stats.get(stats_key)
                if st is None:
                    st = stats[stats_key] = {
                        'kp_id': kp_id, 'name': name, 'path': path,
                        'level': level, 'attempted': 0, 'score_sum': 0.0,
                        'max_sum': 0.0, 'wrong_count': 0, 'students': set(),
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
    gaokao_ids = [key[1] for key in stats if key[0] == 'k']
    kps = {}
    if gaokao_ids:
        kps = {k.id: k for k in GaokaoKp.query.filter(
            GaokaoKp.id.in_(gaokao_ids)).all()}
    out = []
    for stats_key, st in stats.items():
        if stats_key[0] == 'k':
            kp = kps.get(stats_key[1])
            if kp is None:
                continue
            st['name'] = kp.name
            st['path'] = kp.path
            st['level'] = kp.level
        st['student_count'] = len(st.pop('students'))
        st['score_rate'] = (st['score_sum'] / st['max_sum']) if st['max_sum'] else 0.0
        out.append(st)
    out.sort(key=lambda s: (s['score_rate'], -s['attempted'], str(s['kp_id'])))
    return out
