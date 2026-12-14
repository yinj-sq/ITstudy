# -*- coding: utf-8 -*-
"""信息科技题库：来源配对、题图、去重、授权组卷及真实考试判分。"""

import base64
import hashlib
import io
import json
import re
import uuid
from pathlib import Path

import pytest
from flask import Flask

from app import create_app
from app.extensions import db
from app.models import (
    Class,
    ClassroomSession,
    Exam,
    ExamAttempt,
    ExamQuestion,
    PythonAnswer,
    PythonFile,
    Question,
    Result,
    Student,
    SubQuestion,
    Subject,
    SystemConfig,
    Teacher,
    teacher_subject,
)
from app.services import it_bank_import as service
from app.services.scoring_service import score_python_file, score_python_fill_online
from tools import build_tiku_bank as builder

PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2z8AAAAASUVORK5CYII='
)
TOKEN = 't'


@pytest.mark.parametrize(
    'raw,expected',
    [
        ('B&&&，A&&&，B', 'B|A|B'),
        ('感知$%$感知层', '感知//感知层'),
        ('=A3*4$%$=4*A3&&&，=B3*2', '=A3*4//=4*A3|=B3*2'),
    ],
)
def test_ordered_fill_and_alternatives(raw, expected):
    assert builder.parse_sub_answer_line(raw)[0] == expected


@pytest.mark.parametrize('n,scores', [(2, [5, 5]), (3, [3, 3, 4]), (4, [2.5] * 4)])
def test_blank_scores(n, scores):
    assert builder.blank_scores_for(n) == scores


def test_option_tokenizer_does_not_split_code_or_acronyms():
    stem, options = builder.body_options(
        ['错误的是（ ）。A.sum(A)   B.DVD、SSD', 'C.a AND b    D.x < 3']
    )
    assert stem == '错误的是（ ）。'
    assert options == {'A': 'sum(A)', 'B': 'DVD、SSD', 'C': 'a AND b', 'D': 'x &lt; 3'}


def test_image_in_question_header_option_and_table(tmp_path):
    assets = tmp_path / 'src'
    assets.mkdir()
    dest = tmp_path / 'images'
    dest.mkdir()
    (assets / 'out1.png').write_bytes(PNG)
    parser = builder.WordBlocks(assets, dest)
    parser.feed(
        '<body><p><img src="out1.png">【第7题】如图</p><p>A.甲 B.<img src="out1.png"> C.丙 D.丁</p>'
        '<table><tr><td><p>资料<img src="out1.png"></p></td></tr></table></body>'
    )
    a, b, tbl = parser.blocks
    assert a.startswith('【第7题】@@IMG:')
    assert '<img ' in builder.body_options([a, b])[1]['B']
    assert '<td>资料<img ' in builder.build_table_html(tbl)
    assert len(list(dest.iterdir())) == 1


def test_dedup_respects_different_options_and_images():
    q = dict(kind='single', content='以下说法正确的是（ ）。', options='A.甲|B.乙', answer='A')
    swapped = dict(q, options='A.乙|B.甲', answer='B')
    assert builder.choice_key(q) == builder.choice_key(swapped)
    for changed in (
        dict(q, options='A.甲|B.丙'),
        dict(q, content=q['content'] + '<img src="@@IMG:a.png@@" />'),
    ):
        assert builder.choice_key(q) != builder.choice_key(changed)


def test_chapter_answer_sequence_is_checked():
    src = ['---巩固练习---', '【第1题】q1', 'A.a B.b C.c D.d', '【第3题】q3', 'A.甲 B.乙 C.丙 D.丁']
    qs = list(builder.choice_questions(src, chapters=[('章', {1: 'B', 2: 'C'})]))
    assert [(q['background'][-1], q['answer']) for q in qs] == [('1', 'B'), ('3', 'C')]
    with pytest.raises(ValueError):
        list(builder.choice_questions(src, chapters=[('章', {1: 'B'})]))


def test_comprehensive_sample_is_not_real_question_one():
    result = list(
        builder.comprehensive(
            [
                '【第1题】样题背景',
                '（1）说法是否正确？',
                '【参考答案】',
                '（1）对',
                '综合分析真题',
                '【第1题】真题背景',
                '(第1小题 2分,填空) 填入名称。',
            ],
            ['【第1题】', '(第1小题 2分,填空)', '正确答案：甲'],
            '<p>知识点</p>',
        )
    )
    assert [q['content'] for q in result] == ['样题', '第1题']
    sample = result[0]['subs'][0]
    assert (sample['kind'], sample['content'], sample['answer']) == (
        'judge',
        '说法是否正确？',
        '对',
    )
    assert result[1]['subs'][0]['answer'] == '甲'


@pytest.fixture(scope='module')
def app():
    application = create_app()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


def client(app, **values):
    c = app.test_client()
    with c.session_transaction() as sess:
        sess.update(csrf_token=TOKEN, **values)
    return c


@pytest.fixture
def bank(app, tmp_path, monkeypatch):
    suffix = uuid.uuid4().hex[:10]
    prefix = f'信息科技·测试{suffix}·'
    keys = [f'it_test_{k}_{suffix}' for k in ('state', 'version', 'grants')]
    for name, key in zip(('_STATE_KEY', '_IMPORT_VERSION_KEY', '_GRANTS_KEY'), keys):
        monkeypatch.setattr(service, name, key)
    monkeypatch.setattr(service, '_SOURCE_JSON', tmp_path / 'bank.json')
    monkeypatch.setattr(app, 'static_folder', str(tmp_path / 'static'))
    monkeypatch.setitem(app.config, 'UPLOAD_FOLDER', str(tmp_path / 'upload'))
    (tmp_path / 'images').mkdir()
    image_name = hashlib.sha256(PNG).hexdigest() + '.png'
    (tmp_path / 'images' / image_name).write_bytes(PNG)
    image = f'<img src="@@IMG:{image_name}@@" />'
    code = 'a = ①\nprint(②, ③)'
    rel = 'python/23/示例.py'
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text(code, encoding='utf8')
    items = [
        dict(
            kind='single',
            background=prefix + '1',
            content='带图选择',
            options='A.甲|B.' + image,
            answer='B',
            score=1,
        ),
        dict(
            kind='comprehensive',
            background=prefix + '2',
            content='综合',
            background_html=image,
            analysis='知识点汇总',
            score=6,
            subs=[dict(no=1, kind='fill', score=6, content='按序填写', answer='B|A')],
        ),
        dict(
            kind='python_fill',
            background=prefix + '3',
            content=builder.python_code_to_html(code)[0],
            score=10,
            python_file=rel,
            file_name='示例.py',
            python_answers={'1': '8', '2': 'a|8', '3': '4'},
            blank_scores=[3, 3, 4],
        ),
    ]
    (tmp_path / 'bank.json').write_text(
        json.dumps(dict(meta={'version': 2}, questions=items)), encoding='utf8'
    )
    with app.app_context():
        subject = Subject.query.filter_by(name='信息科技').first()
        sid = subject.id
        previous_grants = service.granted_subject_ids()
        teachers = [
            Teacher(
                username='__it_bank_' + suffix + str(n), display_name='题库测试教师', grade='高一'
            )
            for n in range(2)
        ]
        for t in teachers:
            t.set_password(uuid.uuid4().hex)
        cls = Class(name='__it_bank_' + suffix)
        db.session.add_all([*teachers, cls])
        db.session.flush()
        for t in teachers:
            db.session.execute(teacher_subject.insert().values(teacher_id=t.id, subject_id=sid))
        stu = Student(
            name='题库测试学生',
            student_number='__it_bank_' + suffix,
            student_class=cls.name,
            class_id=cls.id,
            has_changed_password=True,
        )
        db.session.add_all([stu, ClassroomSession(class_id=cls.id, is_active=True)])
        db.session.commit()
        teacher_ids, student_id, class_id = [t.id for t in teachers], stu.id, cls.id
        from app.blueprints.auth import invalidate_active_class_cache

        invalidate_active_class_cache()
    try:
        yield prefix, teacher_ids, student_id, sid, image_name, tmp_path
    finally:
        with app.app_context():
            qids = [
                qid
                for (qid,) in db.session.query(Question.id).filter(
                    Question.background.startswith(prefix)
                )
            ]
            PythonAnswer.query.filter_by(student_id=student_id).delete()
            Result.query.filter_by(student_id=student_id).delete()
            ExamAttempt.query.filter_by(student_id=student_id).delete()
            ExamQuestion.query.filter(ExamQuestion.question_id.in_(qids)).delete(
                synchronize_session=False
            )
            Exam.query.filter(Exam.teacher_id.in_(teacher_ids)).delete(synchronize_session=False)
            PythonFile.query.filter(PythonFile.question_id.in_(qids)).delete(
                synchronize_session=False
            )
            for q in Question.query.filter(Question.id.in_(qids)):
                db.session.delete(q)
            db.session.execute(
                teacher_subject.delete().where(teacher_subject.c.teacher_id.in_(teacher_ids))
            )
            Teacher.query.filter(Teacher.id.in_(teacher_ids)).delete(synchronize_session=False)
            Student.query.filter_by(id=student_id).delete()
            ClassroomSession.query.filter_by(class_id=class_id).delete()
            Class.query.filter_by(id=class_id).delete()
            service.set_grants(previous_grants)
            SystemConfig.query.filter(SystemConfig.key.in_(keys)).delete(synchronize_session=False)
            db.session.commit()
            invalidate_active_class_cache()


def test_rollback_on_missing_image(app, bank):
    *_, img, tmp = bank
    (tmp / 'images' / img).unlink()
    with app.app_context():
        with pytest.raises(FileNotFoundError):
            service._run_import()
        assert service.import_state().startswith('failed:')
        assert not Question.query.filter(Question.background.startswith(bank[0])).count()
        (tmp / 'images' / img).write_bytes(PNG)
        assert service._run_import() == 3
        assert service._run_import() == 0
        service.set_grants(set())
        service._run_import()
        assert not service.granted_subject_ids()


def test_teacher_compose_images_export_student_submit(app, bank):
    prefix, teacher_ids, student_id, subject_id, image, tmp = bank
    admin = client(app, is_admin=True, admin_name='测试')
    teacher, other = [
        client(app, is_teacher=True, teacher_id=i, teacher_mode='edit') for i in teacher_ids
    ]
    student = client(app, student_id=student_id, student_name='测试')
    image_url = service._IMG_URL + image
    with app.app_context():
        assert service._run_import() == 3
        assert subject_id in service.granted_subject_ids()
        choice, comp, py = (
            Question.query.filter(Question.background.startswith(prefix))
            .order_by(Question.id)
            .all()
        )
        ids = [choice.id, comp.id, py.id]
        subid = comp.sub_questions[0].id
        assert len(py.python_blanks_dict) == 3
    assert admin.get('/admin/it-bank').status_code == 200
    page = teacher.get('/teacher/it-bank', query_string={'q': '带图选择'}).get_data(as_text=True)
    assert 'A.甲' in page and image_url in page
    assert student.get(image_url).data == PNG
    readonly = client(app, is_teacher=True, teacher_id=teacher_ids[0], teacher_mode='readonly')
    assert readonly.get('/teacher/it-bank').status_code == 302
    headers = {'X-CSRFToken': TOKEN}
    assert (
        teacher.post(
            '/teacher/it-bank/exams', data={'title': '__it_bank_paper'}, headers=headers
        ).status_code
        == 302
    )
    with app.app_context():
        eid = Exam.query.filter_by(teacher_id=teacher_ids[0]).one().id
    # 新语义：考试必须发卷；管理员全局启用用于本用例的整卷导出/答题验证
    assert admin.post(
        f'/admin/exams/toggle/{eid}',
        data={'csrf_token': TOKEN, 'flag': 'is_enabled', 'value': 'true'},
        headers=headers).status_code == 200
    base = f'/teacher/it-bank/exams/{eid}'
    assert (
        other.post(base + '/compose', json={'question_ids': ids}, headers=headers).status_code
        == 403
    )
    for expected in [3, 0]:
        assert (
            teacher.post(base + '/compose', json={'question_ids': ids}, headers=headers).get_json()[
                'added'
            ]
            == expected
        )
    assert teacher.get(base + '/view').status_code == 200
    assert b'data:image/png;base64,' in teacher.get(base + '/export?fmt=html').data
    assert '按序填写' in teacher.get(base + '/export?fmt=md').get_data(as_text=True)
    assert admin.delete(f'/api/questions/{ids[0]}', headers=headers).status_code == 409
    assert admin.post(f'/admin/questions/delete/{ids[0]}', headers=headers).status_code == 400
    page = student.get(f'/online_exam/{eid}')
    assert (
        page.status_code == 200
        and image_url.encode() in page.data
        and '知识点汇总'.encode() not in page.data
    )
    source = student.get(f'/download_python_file/{ids[2]}').get_data(as_text=True)
    solved = source.replace('①', '8').replace('②', 'a').replace('③', '4')
    up = student.post(
        '/upload_python_answer',
        data={'question_id': ids[2], 'file': (io.BytesIO(solved.encode()), 'answer.py')},
        headers=headers,
    )
    assert up.get_json()['success']
    resp = student.post(
        f'/submit_exam/{eid}',
        json={str(ids[0]): 'B', f'sub_{subid}': 'B|A'},
        headers=headers,
    )
    assert resp.status_code == 200, resp.data
    with app.app_context():
        result = Result.query.filter_by(exam_id=eid, student_id=student_id).one()
        assert result.total_score == 17
        result_id = result.id
        exam_row = db.session.get(Exam, eid)
        exam_row.allow_view_results = True
        db.session.commit()
    # 未收卷时查看成绩单不得把“隐藏答案”写回题库（2026-12-09 实测缺陷）
    assert student.get(f'/result/{result_id}').status_code == 200
    with app.app_context():
        db.session.expire_all()
        assert db.session.get(Question, ids[0]).answer == 'B'
        assert db.session.get(SubQuestion, subid).answer == 'B|A'
        assert db.session.get(Question, ids[2]).python_answers_dict
    assert (
        teacher.post(base + '/compose', json={'question_ids': ids}, headers=headers).status_code
        == 409
    )
    admin.post('/admin/it-bank/grants', data={'csrf_token': TOKEN})
    assert teacher.get('/teacher/it-bank').status_code == 403


def test_packaged_questions_and_grading():
    root = Path(__file__).resolve().parents[1] / 'builtin-it-tiku'
    if not (root / 'bank.json').is_file():
        pytest.skip('纯源码环境没有离线题库产物')
    items = json.loads((root / 'bank.json').read_text('utf8'))['questions']
    assert len(set(q['background'] for q in items)) == len(items)
    assert all(q.get('answer') for q in items if q['kind'] in ('single', 'multiple'))
    assert all(s['answer'] and s['content'] for q in items for s in q.get('subs', []))
    refs = set(builder.IMAGE.findall(json.dumps(items)))
    assert refs == {f.name for f in (root / 'images').iterdir()}
    assert all(
        hashlib.sha256((root / 'images' / name).read_bytes()).hexdigest() == Path(name).stem
        for name in refs
    )
    local = Flask('test_it_bank_payload')
    local.config['UPLOAD_FOLDER'] = str(root)
    with local.app_context():
        for q in items:
            if q['kind'] != 'python_fill':
                continue
            ref = PythonFile(file_path=q['python_file'])
            code = ref.read_content(str(root))
            answers = {k: v.split('|')[0] for k, v in q['python_answers'].items()}
            row = Question(
                question_type='python_fill',
                score=10,
                python_answers=json.dumps(q['python_answers']),
                blank_scores=json.dumps(q['blank_scores']),
            )
            solved = re.sub('[①-⑩]', lambda m: answers[str(1 + builder.CIRCLES.index(m[0]))], code)
            assert (
                score_python_file(row, solved, ref) == score_python_fill_online(row, answers) == 10
            ), q['background']
            assert score_python_file(row, code, ref) == 0
            for k in answers:
                assert (
                    score_python_fill_online(row, {k: answers[k]}) == q['blank_scores'][int(k) - 1]
                )
