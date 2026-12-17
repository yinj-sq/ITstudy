# -*- coding: utf-8 -*-
"""按知识点覆盖度与难度配比自动组卷。

支持来源：
- gaokao：内置高考数学题库（按 GaokaoKp 知识点层级，先修上级优先覆盖；
  复制到 Question 副本后挂卷）
- it_bank：内置信息科技题库（通用知识点标签 knowledge_point）
- personal：教师个人题库（owner_teacher_id）
- admin_bank：管理员公共题库（owner_teacher_id 为空且非内置）
"""
from collections import defaultdict

from app.extensions import db
from app.models import (Exam, GaokaoKp, GaokaoQuestion, GaokaoQuestionKp,
                        Question, link_questions_to_exam_bulk,
                        resequence_exam)
from app.services.kp_classifier import split_knowledge_points

_MAX_TOTAL = 200
_GAOKAO_QTYPE_MAP = {
    'single_choice': 'single', 'multi_choice': 'multiple',
    'fill_blank': 'fill', 'free_response': 'short_answer',
    'proof': 'short_answer',
}
# 自动组卷可设定的题型配额键(与组卷页题库题型口径一致)
_QTYPE_QUOTA_KEYS = ('single', 'multiple', 'judge', 'fill',
                     'short_answer', 'python_fill')


def difficulty_band(value):
    """难度分层（difficulty 语义为难度系数/得分率：值越大越容易）。

    内置题库实测值域 0.1–0.7（0.1 为压轴难题，0.6–0.7 为基础送分题），
    旧阈值 easy≥0.7 与数据值域错位，导致 easy 层几乎选不出题
    （送分题全被分入 medium）。按数据分布重设：
      easy   ≥0.6（约 8000 题）
      medium 0.4–0.6（约 4000 题）
      hard   <0.4（约 4000 题）
    用 round(…, 2) 消除 0.6999… 浮点边界误差。
    """
    if value is None:
        return 'medium'
    try:
        v = round(float(value), 2)
    except (TypeError, ValueError):
        return 'medium'
    if v >= 0.6:
        return 'easy'
    if v < 0.4:
        return 'hard'
    return 'medium'


def _gaokao_candidates():
    sources = GaokaoQuestion.query.filter(
        GaokaoQuestion.qtype.in_(list(_GAOKAO_QTYPE_MAP))).all()
    src_ids = [q.id for q in sources]
    kp_map = defaultdict(list)
    if src_ids:
        for row in GaokaoQuestionKp.query.filter(
                GaokaoQuestionKp.question_id.in_(src_ids)).all():
            kp_map[row.question_id].append((row.kp_id, bool(row.is_primary)))
    out = []
    for src in sources:
        mappings = kp_map.get(src.id, [])
        primary = {f'k:{kid}' for kid, prim in mappings if prim}
        all_kps = {f'k:{kid}' for kid, _prim in mappings}
        out.append({
            'type': 'gaokao', 'id': src.id, 'obj': src,
            'difficulty': src.difficulty,
            'band': difficulty_band(src.difficulty),
            'qtype': _GAOKAO_QTYPE_MAP.get(src.qtype, 'short_answer'),
            'kps': primary or all_kps,
            'all_kps': all_kps,
            'score': float(src.score or 0),
        })
    return out


def _question_candidates(source, teacher_id=None):
    query = Question.query.filter(
        Question.question_type.notin_(['comprehensive', 'link']))
    if source == 'it_bank':
        query = query.filter(Question.is_builtin.is_(True),
                             Question.background.startswith('信息科技·'))
    elif source == 'personal':
        if not teacher_id:
            return []
        query = query.filter(Question.owner_teacher_id == teacher_id)
    else:  # admin_bank
        query = query.filter(Question.owner_teacher_id.is_(None),
                             Question.is_builtin.is_(False))
    out = []
    for q in query.all():
        kps = {f'g:{name}' for name in split_knowledge_points(
            q.knowledge_point, max_tags=6)}
        out.append({
            'type': 'question', 'id': q.id, 'obj': q,
            'difficulty': q.difficulty,
            'band': difficulty_band(q.difficulty),
            'qtype': q.question_type,
            'kps': kps, 'all_kps': kps,
            'score': float(q.score or 0),
        })
    return out


def available_sources(teacher_id=None):
    """返回当前角色可用的自动组卷来源选项 [(key, label)]。"""
    if teacher_id:
        # 管理员在「题库管理」中创建、未归属教师的公共题目（owner_teacher_id 为空）
        # 对教师自动组卷同样开放，避免教师端来源里找不到管理员公共题库
        options = [('personal', '我的个人题库'),
                   ('admin_bank', '管理员公共题库')]
        try:
            from app.services import gaokao_import
            from app.services.resource_access import teacher_subject_ids
            if gaokao_import.granted_subject_ids() & teacher_subject_ids(teacher_id):
                options.append(('gaokao', '内置高考数学题库'))
        except Exception:
            pass
        try:
            from app.services import it_bank_import
            if it_bank_import.teacher_can_use_bank(teacher_id):
                options.append(('it_bank', '内置信息科技题库'))
        except Exception:
            pass
        return options
    return [('gaokao', '内置高考数学题库'),
            ('it_bank', '内置信息科技题库'),
            ('admin_bank', '管理员公共题库')]


def source_counts(teacher_id=None):
    """各来源可用题目数量（用于界面明确展示管理员公共题库规模）。"""
    from app.models import Question
    counts = {}
    try:
        counts['admin_bank'] = Question.query.filter(
            Question.owner_teacher_id.is_(None),
            Question.is_builtin.is_(False)).count()
        if teacher_id:
            counts['personal'] = Question.query.filter_by(
                owner_teacher_id=teacher_id).count()
    except Exception:
        pass
    return counts


def load_candidates(source, teacher_id=None):
    if source == 'gaokao':
        return _gaokao_candidates()
    if source in ('it_bank', 'personal', 'admin_bank'):
        return _question_candidates(source, teacher_id=teacher_id)
    return []


def available_generic_kps(teacher_id=None):
    """当前角色可选来源中出现的通用知识点标签（不泄露其他教师个人题库）。"""
    generic = set()
    for source, _label in available_sources(teacher_id):
        if source == 'gaokao':
            continue
        for candidate in _question_candidates(source, teacher_id=teacher_id):
            for kp in candidate['all_kps']:
                if kp.startswith('g:'):
                    generic.add(kp[2:])
    return sorted(generic)


def _kp_prereq_order(source, target_kps):
    """先修/层级顺序：上级（低 level）知识点排在前面。"""
    order = {}
    if source == 'gaokao':
        ids = [int(k.split(':', 1)[1]) for k in target_kps
               if str(k).startswith('k:') and k.split(':', 1)[1].isdigit()]
        if ids:
            for kp in GaokaoKp.query.filter(GaokaoKp.id.in_(ids)).all():
                order[f'k:{kp.id}'] = (kp.level or 0, kp.path or kp.name)
    for k in target_kps:
        if k not in order:
            order[k] = (99, str(k))
    return order


def _distribute_by_difficulty(total, hard, medium, easy):
    """把 total 按难度配比分配到 hard/medium/easy(向下取整，余数给 easy)；
    配比全 0 时返回 any=total（不限难度）。"""
    total = max(0, int(total or 0))
    hard = max(0, int(hard or 0))
    medium = max(0, int(medium or 0))
    easy = max(0, int(easy or 0))
    base = hard + medium + easy
    if base <= 0:
        return {'hard': 0, 'medium': 0, 'easy': 0, 'any': total}
    h = total * hard // base
    m = total * medium // base
    return {'hard': h, 'medium': m, 'easy': total - h - m}


def select_auto_questions(source, easy=0, medium=0, hard=0,
                          target_kps=None, cover_all=False,
                          teacher_id=None, type_quotas=None):
    """贪心选题：优先覆盖未覆盖知识点（先修上级优先），再补足难度配额。

    type_quotas：可选，{qtype: count} 题型配额。非空时总题量以题型配额
    之和为准，难度配比作为各题型内部的难度分布（难度配比全 0 时不限
    难度）；配额之外的题型不选。配额题型缺题时记入 shortages（键为
    "题型×难度"），不影响其他题型配额。
    """
    candidates = load_candidates(source, teacher_id=teacher_id)
    target_kps = {str(k) for k in (target_kps or []) if str(k).strip()}
    if source == 'gaokao':
        # 仅保留可解析的 gaokao 知识点键
        target_kps = {k for k in target_kps if k.startswith('k:')}
    else:
        target_kps = {k for k in target_kps if k.startswith('g:')}
    if target_kps:
        candidates = [c for c in candidates
                      if (c['kps'] | c['all_kps']) & target_kps]
        # 过滤后的候选若其主考点不在选中集合，则按 all_kps 重新计算覆盖集合
        for c in candidates:
            c['kps'] = c['kps'] & target_kps
            if not c['kps']:
                c['kps'] = c['all_kps'] & target_kps
    if cover_all and not target_kps:
        target_kps = set()
        for c in candidates:
            target_kps |= c['kps'] or c['all_kps']
    prereq = _kp_prereq_order(source, target_kps)

    def gain(candidate, covered):
        newly = (candidate['kps'] | candidate['all_kps']) & target_kps - covered
        if not newly:
            return 0.0, 0
        # 上级先修知识点权重更高（level 越小权重越大）
        weight = sum(1.0 / (1 + prereq.get(k, (99, ''))[0]) for k in newly)
        min_level = min(prereq.get(k, (99, ''))[0] for k in newly)
        return weight, -min_level

    hard_n = max(0, int(hard or 0))
    medium_n = max(0, int(medium or 0))
    easy_n = max(0, int(easy or 0))

    selected = []
    covered = set()
    shortages = {}
    used_ids = set()

    def pick(band_pool, label):
        nonlocal covered
        options = [c for c in band_pool
                   if (c['type'], c['id']) not in used_ids]
        if not options:
            shortages[label] = shortages.get(label, 0) + 1
            return
        best = max(
            options,
            key=lambda c: (gain(c, covered), -int(c['id'] or 0)))
        selected.append(best)
        used_ids.add((best['type'], best['id']))
        covered |= (best['kps'] | best['all_kps']) & target_kps

    if type_quotas:
        for qtype in sorted(type_quotas):
            count = max(0, int(type_quotas.get(qtype) or 0))
            if count <= 0:
                continue
            pool = [c for c in candidates if c['qtype'] == qtype]
            alloc = _distribute_by_difficulty(count, hard_n, medium_n, easy_n)
            for band, cnt in (('hard', alloc.get('hard', 0)),
                              ('medium', alloc.get('medium', 0)),
                              ('easy', alloc.get('easy', 0)),
                              ('any', alloc.get('any', 0))):
                band_pool = (pool if band == 'any'
                             else [c for c in pool if c['band'] == band])
                for _ in range(cnt):
                    pick(band_pool, f'{qtype}×{band}')
    else:
        quotas = [('hard', hard_n), ('medium', medium_n), ('easy', easy_n)]
        for band, count in quotas:
            pool = [c for c in candidates if c['band'] == band]
            for _ in range(count):
                pick(pool, band)
    return {
        'selected': selected,
        'covered_kps': covered,
        'target_kps': target_kps,
        'shortages': shortages,
        'candidate_count': len(candidates),
    }


def _resolve_gaokao_questions(selected):
    from app.services import gaokao_import
    src_ids = [c['id'] for c in selected if c['type'] == 'gaokao']
    existing = {}
    if src_ids:
        existing = {q.gaokao_source_id: q for q in Question.query.filter(
            Question.gaokao_source_id.in_(src_ids),
            Question.is_builtin.is_(True)).all()}
    result = []
    for c in selected:
        if c['type'] != 'gaokao':
            result.append(c['obj'])
            continue
        src = c['obj']
        copy = existing.get(src.id)
        if copy is None:
            payload = gaokao_import.question_payload(src)
            kp_names = [kp.name for kp in GaokaoKp.query.join(
                GaokaoQuestionKp,
                GaokaoQuestionKp.kp_id == GaokaoKp.id).filter(
                GaokaoQuestionKp.question_id == src.id,
                GaokaoQuestionKp.is_primary.is_(True)).limit(3).all()]
            copy = Question(
                question_type=_GAOKAO_QTYPE_MAP.get(src.qtype, 'short_answer'),
                content=payload['content'], options=payload['options'],
                answer=payload['answer'], score=payload['score'],
                analysis=payload['analysis'], background=payload['background'],
                is_builtin=True, gaokao_source_id=src.id,
                knowledge_point='、'.join(kp_names) or None,
                difficulty=src.difficulty)
            db.session.add(copy)
            db.session.flush()
            existing[src.id] = copy
        result.append(copy)
    return result


def compose_exam(name, source, counts, target_kps=None, cover_all=False,
                 teacher_id=None, exam_mode='exam', duration=60,
                 subject_id=None, type_quotas=None):
    """执行自动组卷：创建试卷并挂题。返回 (ok, message, exam, report)。

    type_quotas：可选，{qtype: count} 题型配额（键见 _QTYPE_QUOTA_KEYS）。
    非空时总题量以题型配额之和为准；难度配比作为各题型内部的难度分布。
    """
    name = (name or '').strip()
    if not name:
        return False, '试卷名称不能为空', None, None
    stored_name = name[:100]
    if Exam.query.filter_by(name=stored_name).first():
        return False, '试卷名称已存在，请使用其他名称', None, None
    easy = int(counts.get('easy', 0) or 0)
    medium = int(counts.get('medium', 0) or 0)
    hard = int(counts.get('hard', 0) or 0)
    # 题型配额解析：未知键忽略，非正整数按 0 处理
    quotas = {}
    for key in _QTYPE_QUOTA_KEYS:
        val = int(type_quotas.get(key, 0) or 0) if isinstance(
            type_quotas, dict) else 0
        if val > 0:
            quotas[key] = val
    if quotas:
        total = sum(quotas.values())
        if total > _MAX_TOTAL:
            return False, f'总题量需在 1–{_MAX_TOTAL} 之间', None, None
    else:
        quotas = None
        total = easy + medium + hard
        if total < 1 or total > _MAX_TOTAL:
            return False, f'总题量需在 1–{_MAX_TOTAL} 之间', None, None
    allowed_sources = {key for key, _label in available_sources(teacher_id)}
    if source not in allowed_sources:
        return False, '无权使用所选组卷来源', None, None
    if exam_mode not in ('exam', 'practice'):
        exam_mode = 'exam'
    if exam_mode == 'practice':
        duration = None
    else:
        try:
            duration = int(duration or 60)
        except (TypeError, ValueError):
            duration = 60
        if duration < 1:
            duration = 60
    report = select_auto_questions(
        source, easy=easy, medium=medium, hard=hard,
        target_kps=target_kps, cover_all=cover_all,
        teacher_id=teacher_id, type_quotas=quotas)
    selected = report['selected']
    if not selected:
        return False, '没有满足条件的题目（请检查来源/知识点/难度配额）', None, report
    exam = Exam(name=stored_name, subject_id=subject_id,
                teacher_id=teacher_id, is_active=True, is_visible=True,
                is_enabled=False, exam_mode=exam_mode, duration=duration,
                allow_view_results=False)
    db.session.add(exam)
    db.session.flush()
    try:
        questions = _resolve_gaokao_questions(selected)
        qids = [q.id for q in questions]
        link_questions_to_exam_bulk(qids, exam.id)
        resequence_exam(exam.id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    miss = sum(report['shortages'].values())
    msg = f'自动组卷完成：共 {len(selected)} 题'
    if report['shortages']:
        msg += f'（题型/难度配额不足 {miss} 题：{report["shortages"]}）'
    if report['target_kps']:
        uncovered = report['target_kps'] - report['covered_kps']
        if uncovered:
            msg += f'；未覆盖知识点 {len(uncovered)} 个'
    return True, msg, exam, report
