# -*- coding: utf-8 -*-
"""内置高考数学题库回归（2026-12-02）：迁移/授权/组卷/样式/导出。"""
import gzip
import sqlite3
import uuid

import pytest

from app import create_app
from app.extensions import db
from app.models import (BuiltinBankSubject, Exam, ExamQuestion, GaokaoFigure,
                        GaokaoKp, GaokaoOption, GaokaoPaper, GaokaoQuestion,
                        GaokaoQuestionFigure, GaokaoQuestionKp, Question,
                        Subject, SystemConfig, Teacher, teacher_class,
                        teacher_subject)

CSRF = 't'


@pytest.fixture(scope='module')
def app():
    application = create_app()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


def _admin_client(app):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(is_admin=True, admin_name='高考题库管理员', csrf_token=CSRF)
    return client


def _teacher_client(app, teacher_id, mode='edit'):
    client = app.test_client()
    with client.session_transaction() as sess:
        sess.update(is_teacher=True, teacher_id=teacher_id,
                    teacher_name='高考题库教师', teacher_mode=mode,
                    csrf_token=CSRF)
    return client


def _post(client, path, data=None):
    data = dict(data or {})
    data['csrf_token'] = CSRF
    return client.post(path, data=data, headers={'X-CSRFToken': CSRF})


def _make_teacher(app, subject_id, class_id, suffix):
    with app.app_context():
        teacher = Teacher(username=f'__gk_teacher_{suffix}',
                          display_name='高考题库教师')
        teacher.set_password('GkPass123')
        teacher.grade = '高一'
        db.session.add(teacher)
        db.session.flush()
        db.session.execute(teacher_subject.insert().values(
            teacher_id=teacher.id, subject_id=subject_id))
        db.session.execute(teacher_class.insert().values(
            teacher_id=teacher.id, class_id=class_id))
        db.session.commit()
        return teacher.id


def _cleanup(app, teacher_id, subject_id, class_id):
    with app.app_context():
        db.session.execute(teacher_subject.delete().where(
            teacher_subject.c.teacher_id == teacher_id))
        db.session.execute(teacher_class.delete().where(
            teacher_class.c.teacher_id == teacher_id))
        exam_ids = [eid for (eid,) in db.session.query(Exam.id).filter_by(
            teacher_id=teacher_id)]
        if exam_ids:
            db.session.execute(ExamQuestion.__table__.delete().where(
                ExamQuestion.exam_id.in_(exam_ids)))
        Exam.query.filter_by(teacher_id=teacher_id).delete(
            synchronize_session=False)
        # 副本可能被其他残留卷引用：先清 exam_question 再删副本
        copy_ids = [qid for (qid,) in db.session.query(Question.id).filter(
            Question.gaokao_source_id.isnot(None))]
        if copy_ids:
            db.session.execute(ExamQuestion.__table__.delete().where(
                ExamQuestion.question_id.in_(copy_ids)))
        Question.query.filter(Question.gaokao_source_id.isnot(None)).delete(
            synchronize_session=False)
        BuiltinBankSubject.query.delete(synchronize_session=False)
        GaokaoQuestionFigure.query.delete(synchronize_session=False)
        GaokaoQuestionKp.query.delete(synchronize_session=False)
        GaokaoOption.query.delete(synchronize_session=False)
        GaokaoQuestion.query.delete(synchronize_session=False)
        GaokaoFigure.query.delete(synchronize_session=False)
        GaokaoKp.query.delete(synchronize_session=False)
        GaokaoPaper.query.delete(synchronize_session=False)
        Teacher.query.filter_by(id=teacher_id).delete(synchronize_session=False)
        Subject.query.filter_by(id=subject_id).delete(synchronize_session=False)
        from app.models import Class
        Class.query.filter_by(id=class_id).delete(synchronize_session=False)
        db.session.commit()


# ── 迁移 v20 ──────────────────────────────────────────────


def test_v20_columns_exist(app):
    from sqlalchemy import inspect
    with app.app_context():
        for table, cols in (
                ('exam', ('teacher_id', 'paper_font', 'paper_font_size',
                          'paper_font_style', 'paper_header', 'paper_footer',
                          'paper_align', 'paper_title_font',
                          'paper_title_font_size', 'paper_title_font_style',
                          'paper_title_align', 'paper_show_answers',
                          'paper_show_analysis')),
                ('question', ('is_builtin', 'gaokao_source_id', 'analysis')),
                ('gaokao_paper', ('code', 'exam_type', 'year', 'region')),
                ('gaokao_question', ('stem_html', 'source_label',
                                     'answer_text', 'solution_text')),
                ('builtin_bank_subject', ('subject_id',))):
            found = {c['name'] for c in inspect(db.engine).get_columns(table)}
            assert set(cols) <= found, f'{table} 缺列: {set(cols) - found}'


# ── 题干处理与答案提取 ────────────────────────────────────


def test_stem_html_figure_replacement_and_answer_letters():
    from app.services.gaokao_import import (_extract_answer_letters,
                                            _figure_block, _fill_options,
                                            _fix_stem_html)
    block1 = _figure_block({'svg': '<svg viewBox="0 0 1 1"></svg>',
                            'png_path': 'a.png'})
    block2 = _figure_block({'svg': None, 'png_path': 'b.png'})
    html = ('<p>如图，函数 $f(x)$ 的图象见[图]，求值域。</p>'
            '\\FigureLayoutDeclare{img/2000/a_fig1.png}{10cm}{1bp 2bp}')
    fixed = _fix_stem_html(html, [block1])
    assert '[图]' not in fixed and 'FigureLayoutDeclare' not in fixed
    assert '<svg viewBox="0 0 1 1">' in fixed
    assert _extract_answer_letters('选 D.') == ['D']
    assert _extract_answer_letters('C（标准三角形式）') == ['C']
    # 多图：占位符不足时剩余图追加到末尾
    fixed2 = _fix_stem_html('<p>看图[图]</p>', [block1, block2])
    assert fixed2.count('<figure') == 2
    # 选项逐项配图；图不足时剩余空位标记图略
    opts, remaining = _fill_options(['[图]', '[图]'], [block1])
    assert '<svg' in opts[0] and '（图略）' in opts[1] and not remaining


def test_parse_site_paper_keeps_nested_div_content(tmp_path):
    from app.services.gaokao_import import parse_site_paper
    page = tmp_path / 'paper.html'
    page.write_text(
        '<section class="q" id="q1"><div class="stem"><p>读表：</p>'
        '<div class="tblwrap"><table><tr><td>1</td></tr></table></div>'
        '<p class="li">第一小问；</p><p class="li">第二小问。</p></div>'
        '<div class="answer existing"><div class="atext">见解析</div>'
        '<div class="sol"><h4>解题过程</h4><p>先分析：</p>'
        '<div class="math-block">$$x=1$$</div><p>结论成立。</p>'
        '</div></div></section>', encoding='utf-8')
    item = parse_site_paper(page)[0]
    assert '第一小问' in item['stem'] and '第二小问' in item['stem']
    assert 'tblwrap' in item['stem']
    assert '结论成立' in item['sol']
    assert 'math-block' in item['sol']


def test_figure_spatial_filter_and_meta_caption(tmp_path):
    from app.services.gaokao_import import (_figure_belongs,
                                            _normalize_figure_markers,
                                            _pick_option_fids,
                                            parse_site_paper)
    # 同栏邻近保留；跨栏（x 区间不相交）剔除
    assert _figure_belongs((1, 100, 100, 150, 150), 1, 1, (50, 50, 300, 300))
    assert not _figure_belongs((1, 500, 100, 600, 150), 1, 1,
                               (50, 50, 300, 300))
    # 排版声明残留归一为一个图占位；tabular 列宽误入公式时清理
    cleaned = _normalize_figure_markers(
        '题干 [图$]{5.2cm}{13bp 17bp 37bp 11bp} [$图] '
        '${0.8cm}{ 1}$ ${3.0cm}$')
    assert cleaned.count('[图]') == 1 and '[$图]' not in cleaned
    assert '$1$' in cleaned and '${0.8cm}' not in cleaned
    # 选项图多检出碎片时，优先保留带坐标标签的完整图
    info = {1: {'text_labels': '["x"]'}, 2: {'text_labels': '[]'},
            3: {'text_labels': '["y"]'}, 4: {'text_labels': '[]'},
            5: {'text_labels': '["O"]'}, 6: {'text_labels': '[]'}}
    assert _pick_option_fids([1, 2, 3, 4, 5, 6], 4, info) == [1, 2, 3, 5]
    page = tmp_path / 'fig.html'
    page.write_text(
        '<section class="q" id="q1"><div class="stem"><p>如图，求值[图]</p></div>'
        '<figure class="figbox"><svg viewBox="0 0 1 1"></svg>'
        '<figcaption>SVG 矢量重建 · vector_svg</figcaption></figure>'
        '</section>', encoding='utf-8')
    item = parse_site_paper(page)[0]
    assert item['figures']
    assert '矢量重建' not in ''.join(item['figures'])


def test_sanitize_rich_text_keeps_svg_but_drops_scripts():
    from app.filters import sanitize_rich_text
    html = ('<p class="li">如图<figure class="figbox">'
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" '
            'onload="alert(1)"><path d="M0 0" fill="#000"></path>'
            '<text x="1" y="2">P</text></svg></figure></p>'
            '<table class="tbl"><tr><td colspan="2">1</td></tr></table>'
            '<script>alert(1)</script>')
    out = str(sanitize_rich_text(html))
    assert 'viewBox="0 0 10 10"' in out
    assert '<figure' in out and '<path' in out and '<text' in out
    assert '<table class="tbl"><tr><td colspan="2">1</td></tr></table>' in out
    assert 'onload' not in out and '<script' not in out


# ── 导入服务（小样本 SQLite）───────────────────────────────


def _sample_gz(tmp_path):
    db_path = tmp_path / 'sample.db'
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.executescript('''
    CREATE TABLE paper (id INTEGER PRIMARY KEY, code TEXT UNIQUE,
      exam_type TEXT, year INTEGER, region TEXT, paper_name TEXT, track TEXT);
    CREATE TABLE question (id INTEGER PRIMARY KEY, paper_id INTEGER, seq INTEGER,
      section TEXT, qtype TEXT, stem_text TEXT, stem_html TEXT,
      option_count INTEGER, score REAL, difficulty REAL,
      page_from INTEGER, page_to INTEGER, bbox_x0 REAL, bbox_y0 REAL,
      bbox_x1 REAL, bbox_y1 REAL, text_source TEXT DEFAULT 'pdf_text',
      text_quality REAL, has_figure INTEGER DEFAULT 0, review_state TEXT DEFAULT 'auto',
      created_at TEXT DEFAULT '');
    CREATE TABLE question_source (question_id INTEGER PRIMARY KEY,
      paper_id INTEGER, source_no TEXT, source_label TEXT);
    CREATE TABLE question_option (id INTEGER PRIMARY KEY, question_id INTEGER,
      label TEXT, content TEXT, content_latex TEXT, is_correct INTEGER);
    CREATE TABLE answer (id INTEGER PRIMARY KEY, question_id INTEGER UNIQUE,
      answer_text TEXT, solution_text TEXT, solution_latex TEXT, status TEXT,
      source_type TEXT, source_ref TEXT, source_url TEXT, confidence REAL,
      verify_state TEXT DEFAULT 'unverified', verified_by TEXT, updated_at TEXT DEFAULT '');
    CREATE TABLE knowledge_point (id INTEGER PRIMARY KEY, code TEXT UNIQUE,
      name TEXT, parent_id INTEGER, level INTEGER, path TEXT,
      curriculum_ref TEXT, textbook_ref TEXT, exam_weight REAL,
      description TEXT, created_at TEXT DEFAULT '');
    CREATE TABLE question_knowledge (question_id INTEGER, kp_id INTEGER,
      weight REAL, is_primary INTEGER, method TEXT, evidence TEXT,
      confidence REAL);
    CREATE TABLE figure (id INTEGER PRIMARY KEY, kind TEXT, svg TEXT,
      svg_path TEXT, png_path TEXT, tikz TEXT, width_pt REAL, height_pt REAL,
      view_box TEXT, text_labels TEXT, label_source TEXT, figure_hash TEXT,
      page_no INTEGER, bbox_x0 REAL, bbox_y0 REAL, bbox_x1 REAL, bbox_y1 REAL,
      reconstruct_state TEXT DEFAULT 'raw', confidence REAL, created_at TEXT DEFAULT '');
    CREATE TABLE question_figure (question_id INTEGER, figure_id INTEGER,
      role TEXT DEFAULT 'stem', order_index INTEGER DEFAULT 0);
    ''')
    cur.executemany(
        'INSERT INTO paper VALUES (?,?,?,?,?,?,?)',
        [(1, 'PG-2000-全国', '普通高考', 2000, '全国', '2000年全国卷', None),
         (2, 'QC-2000-上海', '春季高考', 2000, '上海', '2000年上海春考', '文')])
    cur.executemany(
        'INSERT INTO question (id, paper_id, seq, section, qtype, stem_text,'
        ' stem_html, option_count, score, difficulty, page_from, page_to,'
        ' text_source, text_quality, has_figure, review_state, created_at)'
        ' VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [(1, 1, 1, '一、选择题', 'single_choice', '复数 $z$ 的运算',
          '<p>复数 $z_1=3+i$，则 $z$ 在复平面内位于（$\\quad$）[图]</p>',
          4, 5.0, 0.6, 1, 1, 'pdf_text', 0.9, 1, 'auto', ''),
         (2, 1, 2, '二、填空题', 'fill_blank', '求值',
          '<p>若 $x^2=4$，则 $x=$____。</p>', 0, 5.0, 0.8, 1, 1,
          'pdf_text', 0.9, 0, 'auto', ''),
         (3, 1, 3, '三、解答题', 'free_response', '证明',
          '<p>证明 $\\sqrt2$ 是无理数。</p>', 0, 12.0, 0.5, 1, 1,
          'pdf_text', 0.9, 0, 'auto', '')])
    cur.executemany(
        'INSERT INTO question_source VALUES (?,?,?,?)',
        [(1, 1, '1', '2000年全国卷第1题'),
         (2, 1, '2', '2000年全国卷第2题'),
         (3, 1, '3', '2000年全国卷第3题')])
    cur.executemany(
        'INSERT INTO question_option VALUES (?,?,?,?,?,?)',
        [(1, 1, 'A', '第一象限', None, 0), (2, 1, 'B', '第二象限', None, 0),
         (3, 1, 'C', '第三象限', None, 0), (4, 1, 'D', '第四象限', None, 1)])
    cur.executemany(
        'INSERT INTO answer VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
        [(1, 1, 'D', '由实部正、虚部负知在第四象限，选 D.', None, 'existing',
          'model', None, None, 0.9, 'auto_checked', None, ''),
         (2, 2, '$x=\\pm2$', '$x^2=4$ 得 $x=\\pm2$。', None, 'existing',
          'pdf_original', None, None, 0.9, 'auto_checked', None, ''),
         (3, 3, '见解析', '反证法：设 $\\sqrt2=p/q$ 推导矛盾。', None,
          'existing', 'model', None, None, 0.9, 'auto_checked', None, '')])
    cur.execute("INSERT INTO knowledge_point VALUES (1,'GZ.01','集合',NULL,1,'集合',NULL,NULL,1.0,NULL,'')")
    cur.execute("INSERT INTO question_knowledge VALUES (1,1,1.0,1,'rule',NULL,0.9)")
    cur.execute("INSERT INTO figure VALUES (1,'vector_svg',NULL,"
                "'data/assets\\svg\\a.svg','data/assets\\png\\a.png',NULL,"
                "100,80,NULL,NULL,'none',NULL,1,NULL,NULL,NULL,NULL,'raw',0.9,'')")
    cur.execute("INSERT INTO question_figure VALUES (1,1,'stem',0)")
    conn.commit()
    conn.close()
    gz = tmp_path / 'sample.db.gz'
    with open(db_path, 'rb') as src, gzip.open(gz, 'wb') as dst:
        dst.write(src.read())
    return gz


def _site_sample(tmp_path):
    """构造 site 成品样本（人工校对后的干净题干：列表/填空/内嵌图形）。"""
    site = tmp_path / 'site' / 'papers'
    site.mkdir(parents=True)
    (site / 'PG-2000-全国.html').write_text(r'''<!DOCTYPE html><html><body>
<section class="q" id="q1"><div class="stem"><p>复数 $z_1=3+i$，则 $z$ 在复平面内位于（$\quad$）[图]</p></div>
<figure class="figbox"><svg class="fig" viewBox="0 0 10 10"><path d="M0 0"/></svg></figure>
<ul class="opts"><li><b>A</b><span>第一象限</span></li><li><b>B</b><span>第二象限</span></li><li><b>C</b><span>第三象限</span></li><li><b>D</b><span>第四象限</span></li></ul>
<div class="answer existing"><div class="atext">$D$</div><div class="sol"><h4>解题过程</h4><p>实部正、虚部负，选 $D$.</p></div></div>
</section>
<section class="q" id="q2"><div class="stem"><p>若 $x^2=4$，则 $x=$\underline{\quad\quad}.</p></div>
<div class="answer existing"><div class="atext">$x=\pm2$</div><div class="sol"><h4>解题过程</h4><p>开方得 $x=\pm2$。</p></div></div>
</section>
<section class="q" id="q3"><div class="stem"><p>下列命题正确的是</p><p class="li">若 $a=b$，则 $a^2=b^2$；</p><p class="li">若 $a^2=b^2$，则 $a=b$.</p></div>
<div class="answer existing"><div class="atext">见解析</div><div class="sol"><h4>解题过程</h4><p>第一条正确，第二条需 $a,b$ 同号。</p></div></div>
</section>
</body></html>''', encoding='utf-8')
    (site / 'QC-2000-上海.html').write_text(r'''<section class="q" id="q1"><div class="stem"><p>春考题干。</p></div>
<div class="answer existing"><div class="atext">$1$</div><div class="sol"><h4>解题过程</h4><p>略。</p></div></div>
</section>''', encoding='utf-8')
    return site


def test_run_import_from_sample_gz(app, tmp_path, monkeypatch):
    from app.services import gaokao_import as svc
    gz = _sample_gz(tmp_path)
    site = _site_sample(tmp_path)
    monkeypatch.setattr(svc, '_SOURCE_GZ', str(gz))
    monkeypatch.setattr(svc, '_SITE_DIR', str(site))
    monkeypatch.setattr(svc, '_CACHE_DB', str(tmp_path / 'cache.db'))
    with app.app_context():
        svc._run_import()
        assert svc.import_state() == 'done'
        assert SystemConfig.get(svc._VERSION_KEY) == svc._IMPORT_VERSION
        assert GaokaoPaper.query.count() == 2
        assert GaokaoQuestion.query.count() == 3
        q1 = db.session.get(GaokaoQuestion, 1)
        # site 成品：内嵌 SVG 图（与题天然对应）、无宏残留
        assert '<svg class="fig"' in q1.stem_html
        assert 'FigureLayoutDeclare' not in q1.stem_html
        assert q1.answer_text == '$D$'
        assert '选 $D$' in q1.solution_text
        assert GaokaoOption.query.count() == 4
        q2 = db.session.get(GaokaoQuestion, 2)
        assert 'underline' in q2.stem_html and '____' not in q2.stem_html
        q3 = db.session.get(GaokaoQuestion, 3)
        assert 'class="li"' in q3.stem_html
        assert GaokaoKp.query.count() == 1
        assert svc.bank_counts()['questions'] == 3
        # 幂等：重跑清空重导，数量不变
        svc._run_import()
        assert GaokaoQuestion.query.count() == 3


# ── 授权与教师访问 ────────────────────────────────────────


def test_admin_grants_and_teacher_access(app):
    suffix = uuid.uuid4().hex[:8]
    from app.models import Class
    with app.app_context():
        subject = Subject(name=f'数学_{suffix}')
        cls = Class(name=f'高考班_{suffix}')
        db.session.add_all([subject, cls])
        db.session.commit()
        subject_id, class_id = subject.id, cls.id
    teacher_id = _make_teacher(app, subject_id, class_id, suffix)
    admin = _admin_client(app)
    try:
        assert admin.get('/admin/builtin-bank').status_code == 200
        # 未授权：教师编辑模式也 403
        edit = _teacher_client(app, teacher_id)
        assert edit.get('/teacher/builtin-bank').status_code == 403
        # 授权数学学科
        _post(admin, '/admin/builtin-bank/grants',
              {'subject_ids': [str(subject_id)]})
        assert edit.get('/teacher/builtin-bank').status_code == 200
        page = edit.get('/teacher/builtin-bank').get_data(as_text=True)
        assert '高考数学题库' in page
        # 只读模式拒绝
        readonly = _teacher_client(app, teacher_id, mode='readonly')
        assert readonly.get('/teacher/builtin-bank').status_code in (302, 403)
    finally:
        _cleanup(app, teacher_id, subject_id, class_id)


# ── 组卷 / 样式 / 导出 ────────────────────────────────────


def _seed_bank_questions(app):
    with app.app_context():
        # 清理上次失败运行的残留，保证幂等
        GaokaoQuestionFigure.query.delete(synchronize_session=False)
        GaokaoQuestionKp.query.delete(synchronize_session=False)
        GaokaoOption.query.delete(synchronize_session=False)
        GaokaoQuestion.query.delete(synchronize_session=False)
        GaokaoFigure.query.delete(synchronize_session=False)
        GaokaoKp.query.delete(synchronize_session=False)
        GaokaoPaper.query.delete(synchronize_session=False)
        db.session.commit()
        code = 'PG-TEST-' + uuid.uuid4().hex[:8]
        paper = GaokaoPaper(code=code, exam_type='普通高考', year=2020,
                            region='测试', paper_name='测试卷')
        db.session.add(paper)
        db.session.flush()
        q1 = GaokaoQuestion(paper_id=paper.id, seq=1, qtype='single_choice',
                            stem_html='<p>集合 $A=\\{1,2\\}$，则 $|A|=$（$\\quad$）</p>',
                            option_count=2, score=5.0, source_label='测试卷第1题',
                            answer_text='B', solution_text='元素个数为 2，选 B.')
        q2 = GaokaoQuestion(paper_id=paper.id, seq=2, qtype='fill_blank',
                            stem_html='<p>若 $x+1=2$，则 $x=$____。</p>',
                            score=5.0, source_label='测试卷第2题',
                            answer_text='$1$', solution_text='移项得 $x=1$。')
        db.session.add_all([q1, q2])
        db.session.flush()
        db.session.add_all([
            GaokaoOption(question_id=q1.id, label='A', content='$|x|$'),
            GaokaoOption(question_id=q1.id, label='B', content='$2$'),
        ])
        db.session.commit()
        return paper.id, q1.id, q2.id


def test_teacher_compose_style_and_export(app):
    suffix = uuid.uuid4().hex[:8]
    from app.models import Class
    with app.app_context():
        subject = Subject(name=f'数学_{suffix}')
        cls = Class(name=f'高考班_{suffix}')
        db.session.add_all([subject, cls])
        db.session.commit()
        subject_id, class_id = subject.id, cls.id
    teacher_id = _make_teacher(app, subject_id, class_id, suffix)
    admin = _admin_client(app)
    _post(admin, '/admin/builtin-bank/grants', {'subject_ids': [str(subject_id)]})
    _seed_bank_questions(app)
    edit = _teacher_client(app, teacher_id)
    try:
        # 创建试卷
        resp = _post(edit, '/teacher/builtin-bank/exams',
                     {'title': f'测试高考卷_{suffix}'})
        assert resp.status_code == 302
        with app.app_context():
            exam = Exam.query.filter_by(teacher_id=teacher_id).one()
            exam_id = exam.id
            assert not exam.is_enabled and exam.subject_id == subject_id
        # 组卷（复制挂卷）
        with app.app_context():
            ids = [q.id for q in GaokaoQuestion.query.all()]
        resp = edit.post(f'/teacher/builtin-bank/exams/{exam_id}/compose',
                         json={'question_ids': ids},
                         headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 200 and resp.get_json()['added'] == 2
        with app.app_context():
            copies = Question.query.filter(
                Question.gaokao_source_id.in_(ids)).all()
            assert len(copies) == 2
            for copy in copies:
                assert copy.is_builtin and copy.analysis
            # 选项内的 LaTeX 竖线不得与 "|" 分隔符冲突
            assert any('&#124;' in (copy.options or '') for copy in copies)
            linked = {qid for (qid,) in db.session.query(
                ExamQuestion.question_id).filter_by(exam_id=exam_id)}
            assert linked == {c.id for c in copies}
        # 副本复用：重复组卷不新增副本
        resp = edit.post(f'/teacher/builtin-bank/exams/{exam_id}/compose',
                         json={'question_ids': ids},
                         headers={'X-CSRFToken': CSRF})
        assert resp.get_json()['added'] == 0
        with app.app_context():
            assert Question.query.filter(
                Question.gaokao_source_id.in_(ids)).count() == 2
        # 样式保存
        _post(edit, f'/teacher/builtin-bank/exams/{exam_id}/style', {
            'title': f'样式卷_{suffix}', 'paper_font': '黑体',
            'paper_font_size': '14pt', 'paper_align': 'center',
            'paper_header': f'测试中学_{suffix}', 'paper_footer': '数学试卷',
        })
        with app.app_context():
            exam = db.session.get(Exam, exam_id)
            assert exam.paper_font == '黑体'
            assert exam.paper_font_size == '14pt'
            assert exam.paper_align == 'center'
            assert exam.paper_header == f'测试中学_{suffix}'
        # 非法字号/字体回退
        _post(edit, f'/teacher/builtin-bank/exams/{exam_id}/style', {
            'title': exam.name, 'paper_font': '非法字体',
            'paper_font_size': '99pt', 'paper_align': 'right',
        })
        with app.app_context():
            exam = db.session.get(Exam, exam_id)
            assert exam.paper_font == '宋体'
            assert exam.paper_font_size == '12pt'
            assert exam.paper_align == 'left'
        # 恢复完整样式后再验证导出/卷面
        _post(edit, f'/teacher/builtin-bank/exams/{exam_id}/style', {
            'title': f'样式卷_{suffix}', 'paper_font': '黑体',
            'paper_font_size': '14pt', 'paper_align': 'center',
            'paper_header': f'测试中学_{suffix}', 'paper_footer': '数学试卷',
        })
        # 导出 HTML / Markdown
        html = edit.get(
            f'/teacher/builtin-bank/exams/{exam_id}/export?fmt=html')
        assert html.status_code == 200
        assert 'text/html' in html.headers['Content-Type']
        body = html.get_data(as_text=True)
        assert '样式卷' in body and 'katex.min.css' in body
        # 标题/字体/字号/对齐/页眉页脚均写入导出 HTML
        assert '黑体' in body and 'font-size: 14pt' in body
        assert 'text-align: center' in body
        assert f'测试中学_{suffix}' in body and '数学试卷' in body
        md = edit.get(f'/teacher/builtin-bank/exams/{exam_id}/export?fmt=md')
        assert md.status_code == 200
        md_body = md.get_data(as_text=True)
        assert md_body.startswith(f'> 测试中学_{suffix}')
        assert '# 样式卷' in md_body
        # 卷面页
        view = edit.get(
            f'/teacher/builtin-bank/exams/{exam_id}/view')
        assert view.status_code == 200
        view_body = view.get_data(as_text=True)
        assert '打印试卷' in view_body
        assert f'测试中学_{suffix}' in view_body and '数学试卷' in view_body
        # 标题独立字号/字形/对齐；卷面可关闭答案解析
        _post(edit, f'/teacher/builtin-bank/exams/{exam_id}/style', {
            'title': f'样式卷_{suffix}', 'paper_font': '黑体',
            'paper_font_size': '14pt', 'paper_font_style': 'bold',
            'paper_title_font': '楷体', 'paper_title_font_size': '24pt',
            'paper_title_font_style': 'italic',
            'paper_title_align': 'left', 'paper_align': 'justify',
            'paper_header': f'测试中学_{suffix}', 'paper_footer': '数学试卷',
            'paper_show_answers': '0', 'paper_show_analysis': '0',
        })
        body = edit.get(
            f'/teacher/builtin-bank/exams/{exam_id}/export?fmt=html'
        ).get_data(as_text=True)
        assert 'font-size: 24pt' in body and 'font-style: italic' in body
        assert 'text-align: left' in body and 'font-weight: 700' in body
        assert '答案与解析' not in body
        view_body = edit.get(
            f'/teacher/builtin-bank/exams/{exam_id}/view'
        ).get_data(as_text=True)
        assert '答案与解析' not in view_body
        md_body = edit.get(
            f'/teacher/builtin-bank/exams/{exam_id}/export?fmt=md'
        ).get_data(as_text=True)
        assert '<details>' not in md_body
        # 其他教师不能碰该卷
        other = _make_teacher(app, subject_id, class_id, suffix + 'x')
        stranger = _teacher_client(app, other)
        assert stranger.post(
            f'/teacher/builtin-bank/exams/{exam_id}/toggle',
            data={'csrf_token': CSRF},
            headers={'X-CSRFToken': CSRF}).status_code == 403
    finally:
        with app.app_context():
            # 本测试创建的教师（含"其他教师"）统一按前缀清理并提交
            others = Teacher.query.filter(
                Teacher.username.like(f'__gk_teacher_{suffix}%')).all()
            for t in others:
                db.session.execute(teacher_subject.delete().where(
                    teacher_subject.c.teacher_id == t.id))
                db.session.execute(teacher_class.delete().where(
                    teacher_class.c.teacher_id == t.id))
            other_ids = [t.id for t in others]
            if other_ids:
                other_exam_ids = [eid for (eid,) in db.session.query(
                    Exam.id).filter(Exam.teacher_id.in_(other_ids))]
                if other_exam_ids:
                    db.session.execute(ExamQuestion.__table__.delete().where(
                        ExamQuestion.exam_id.in_(other_exam_ids)))
                    Exam.query.filter(Exam.id.in_(other_exam_ids)).delete(
                        synchronize_session=False)
            for t in others:
                Teacher.query.filter_by(id=t.id).delete(
                    synchronize_session=False)
            db.session.commit()
        _cleanup(app, teacher_id, subject_id, class_id)


def test_compose_blocked_after_results(app):
    suffix = uuid.uuid4().hex[:8]
    from app.models import Class, Result
    with app.app_context():
        subject = Subject(name=f'数学_{suffix}')
        cls = Class(name=f'高考班_{suffix}')
        db.session.add_all([subject, cls])
        db.session.commit()
        subject_id, class_id = subject.id, cls.id
    teacher_id = _make_teacher(app, subject_id, class_id, suffix)
    admin = _admin_client(app)
    _post(admin, '/admin/builtin-bank/grants', {'subject_ids': [str(subject_id)]})
    _seed_bank_questions(app)
    edit = _teacher_client(app, teacher_id)
    try:
        _post(edit, '/teacher/builtin-bank/exams', {'title': f'锁测试卷_{suffix}'})
        with app.app_context():
            exam_id = Exam.query.filter_by(teacher_id=teacher_id).one().id
        with app.app_context():
            db.session.add(Result(exam_id=exam_id, student_id=None,
                                  total_score=10,
                                  submit_time=db.func.now()))
            db.session.commit()
        resp = edit.post(f'/teacher/builtin-bank/exams/{exam_id}/compose',
                         json={'question_ids': [1]},
                         headers={'X-CSRFToken': CSRF})
        assert resp.status_code == 409
    finally:
        with app.app_context():
            Result.query.filter_by(exam_id=exam_id).delete(
                synchronize_session=False)
            db.session.commit()
        _cleanup(app, teacher_id, subject_id, class_id)
