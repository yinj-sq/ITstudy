# -*- coding: utf-8 -*-
"""练习模式成绩趋势聚合：同一学生多次 Result 的总分与单题进步。"""
import json
from collections import defaultdict


def _scores_map(result):
    try:
        value = json.loads(result.scores or '{}')
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def _score_for(scores, question_id):
    value = scores.get(str(question_id))
    if value is None:
        value = scores.get(question_id, 0)
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def build_practice_trend(results, questions, students):
    """按学生分组练习成绩，返回模板所需的汇总与图表数据。

    results 已按 submit_time 升序；students 为 {student_id: Student}。
    """
    grouped = defaultdict(list)
    for result in results:
        grouped[result.student_id].append(result)

    student_rows = []
    chart_labels_count = 0
    for student_id, rows in grouped.items():
        rows.sort(key=lambda r: (r.submit_time, r.id))
        student = students.get(student_id)
        attempts = []
        for row in rows:
            scores = _scores_map(row)
            attempts.append({
                'result_id': row.id,
                'submit_time': row.submit_time,
                'total_score': float(row.total_score or 0),
                'scores': scores,
            })
        chart_labels_count = max(chart_labels_count, len(attempts))
        totals = [a['total_score'] for a in attempts]
        first_total = totals[0] if totals else 0.0
        last_total = totals[-1] if totals else 0.0
        question_rows = []
        for question in questions:
            max_score = float(question.score or 0)
            first_score = _score_for(attempts[0]['scores'], question.id)
            last_score = _score_for(attempts[-1]['scores'], question.id)
            first_rate = (first_score / max_score * 100
                          if max_score else 0.0)
            last_rate = (last_score / max_score * 100
                         if max_score else 0.0)
            question_rows.append({
                'id': question.id,
                'content': question.content,
                'question_type': question.question_type,
                'max_score': max_score,
                'first_score': first_score,
                'last_score': last_score,
                'first_rate': round(first_rate, 1),
                'last_rate': round(last_rate, 1),
                'delta': round(last_rate - first_rate, 1),
            })
        student_rows.append({
            'student_id': student_id,
            'name': getattr(student, 'name', f'学生{student_id}'),
            'student_number': getattr(student, 'student_number', ''),
            'attempt_count': len(attempts),
            'attempts': attempts,
            'totals': totals,
            'first_total': first_total,
            'last_total': last_total,
            'best_total': max(totals) if totals else 0.0,
            'delta': round(last_total - first_total, 1),
            'question_rows': question_rows,
        })

    student_rows.sort(key=lambda r: (r['name'] or '', r['student_id']))
    question_stats = []
    for index, question in enumerate(questions):
        first_rates = []
        last_rates = []
        for row in student_rows:
            q = row['question_rows'][index]
            if q['max_score']:
                first_rates.append(q['first_rate'])
                last_rates.append(q['last_rate'])
        first_avg = round(sum(first_rates) / len(first_rates), 1) if first_rates else 0.0
        last_avg = round(sum(last_rates) / len(last_rates), 1) if last_rates else 0.0
        question_stats.append({
            'id': question.id,
            'content': question.content,
            'question_type': question.question_type,
            'max_score': float(question.score or 0),
            'first_rate': first_avg,
            'last_rate': last_avg,
            'delta': round(last_avg - first_avg, 1),
            'students': len(first_rates),
        })

    return {
        'students': student_rows,
        'question_stats': question_stats,
        'attempt_labels': [f'第{i + 1}次' for i in range(chart_labels_count)],
        'student_count': len(student_rows),
        'attempt_count': sum(r['attempt_count'] for r in student_rows),
    }
