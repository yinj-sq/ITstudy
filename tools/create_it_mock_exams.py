# -*- coding: utf-8 -*-
"""生成 21 套信息科技合格考模拟卷。

两种模式：
- 默认（开发机一次性）：直接写入本机 itstudy 数据库；
- ``--export-json [路径]``：只读 bank.json，生成随安装包分发的
  builtin-it-tiku/mock_exams.json（不连接数据库），供首次启动 seed。

组成：每套 25 道 2025 级单选题 + 3 道 Python 题 + 1 道综合分析题（不含样题）。
选择顺序：三类题均从正式题库末尾向前取，第 1 套取最后一批，第 2 套取其前一批，
依此类推；卷内顺序保持“从后往前”的选取顺序。试卷归属“信息科技”学科。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

COUNT = 21
CHOICES, PYTHONS, COMPREHENSIVE = 25, 3, 1
PREFIX = '信息科技·'
DEFAULT_JSON = ROOT / 'builtin-it-tiku' / 'mock_exams.json'


def _take_back(seq, size, index):
    end = len(seq) - index * size
    return list(reversed(seq[end - size:end]))


def build_plans(bank):
    """返回 [(试卷名, [question background, ...]), ...]，纯数据、可测试。"""
    singles = [q for q in bank if q['kind'] == 'single'
               and q['background'].startswith('信息科技·2025级选择题·')]
    pythons = [q for q in bank if q['kind'] == 'python_fill']
    comps = [q for q in bank if q['kind'] == 'comprehensive'
             and q['content'] != '样题']
    assert len(singles) >= COUNT * CHOICES, len(singles)
    assert len(pythons) >= COUNT * PYTHONS, len(pythons)
    assert len(comps) >= COUNT * COMPREHENSIVE, len(comps)
    plans = []
    for i in range(COUNT):
        items = (_take_back(singles, CHOICES, i)
                 + _take_back(pythons, PYTHONS, i) + [comps[-1 - i]])
        plans.append((f'2025级信息科技综合试卷{i + 1}',
                      [q['background'] for q in items]))
    return plans


def export_json(bank_path, output_path):
    bank = json.loads(Path(bank_path).read_text(encoding='utf-8'))
    plans = build_plans(bank['questions'])
    payload = {
        'meta': {
            'version': 1,
            'subject': '信息科技',
            'count': COUNT,
            'questions_per_exam': {
                'single': CHOICES,
                'python_fill': PYTHONS,
                'comprehensive': COMPREHENSIVE,
            },
        },
        'exams': [{
            'name': name,
            'duration': 60,
            'is_active': True,
            'is_visible': True,
            'is_enabled': False,
            'is_collected': False,
            'allow_view_results': True,
            'paper_show_answers': True,
            'paper_show_analysis': True,
            'questions': questions,
        } for name, questions in plans],
    }
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'已生成 {target}：{len(plans)} 套，每套 '
          f'{CHOICES + PYTHONS + COMPREHENSIVE} 题')


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if '--export-json' in argv:
        index = argv.index('--export-json')
        output = argv[index + 1] if index + 1 < len(argv) else str(DEFAULT_JSON)
        bank_path = Path(ROOT) / 'builtin-it-tiku' / 'bank.json'
        bank = json.loads(bank_path.read_text(encoding='utf-8'))
        export_json(bank_path, output)
        return

    from app import create_app
    from app.config import Config
    from app.extensions import db
    from app.models import (Exam, Question, Subject, exam_questions_ordered,
                            link_questions_to_exam_bulk, resequence_exam)
    from app.services import it_bank_import

    assert Config.DB_NAME == 'itstudy', f'拒绝写入非项目库：{Config.DB_NAME}'
    bank = json.loads(it_bank_import._SOURCE_JSON.read_text(encoding='utf-8'))['questions']
    plans = build_plans(bank)

    app = create_app()
    with app.app_context():
        subject = Subject.query.filter_by(name='信息科技').one()
        by_background = {q.background: q for q in Question.query.filter(
            Question.is_builtin.is_(True),
            Question.background.startswith(PREFIX)).all()}
        missing = [background for _name, items in plans for background in items
                   if background not in by_background]
        assert not missing, f'正式题库缺少 {len(missing)} 道题：{missing[:3]}'
        names = [name for name, _ in plans]
        existing = [e.name for e in Exam.query.filter(Exam.name.in_(names)).all()]
        assert not existing, f'以下同名试卷已存在，停止：{existing[:3]}'

        created = []
        for name, backgrounds in plans:
            exam = Exam(name=name, subject_id=subject.id, duration=60,
                        is_active=True, is_visible=True, is_enabled=False,
                        allow_view_results=True, paper_show_answers=True,
                        paper_show_analysis=True)
            db.session.add(exam)
            db.session.flush()
            ids = [by_background[background].id for background in backgrounds]
            assert link_questions_to_exam_bulk(ids, exam.id) == len(ids)
            resequence_exam(exam.id)
            created.append(exam)
        db.session.commit()

        for exam in created:
            rows = exam_questions_ordered(exam.id)
            assert len(rows) == CHOICES + PYTHONS + COMPREHENSIVE, len(rows)
            kinds = [q.question_type for q, _seq in rows]
            assert kinds.count('single') == CHOICES
            assert kinds.count('python_fill') == PYTHONS
            assert kinds.count('comprehensive') == COMPREHENSIVE
            print(f'{exam.name}：{len(rows)} 题，满分 '
                  f'{sum(q.score for q, _seq in rows):g}，学科={subject.name}，'
                  f'首个选择={rows[0][0].background}，综合={rows[-1][0].background}')


if __name__ == '__main__':
    main()
