# -*- coding: utf-8 -*-
"""内置高考数学题库导入：builtin-gaokao/gaokao.db.gz → PostgreSQL。

源库（SQLite，随安装包分发）为 777 卷 / 16,321 题 / 28,169 选项 /
351 知识点 / 3,146 图。导入为一次性幂等操作：完成态写入
SystemConfig('gaokao_import_state') = 'done' 后不再执行；失败可经
管理端「重新导入」重试。

图形文件外置于 static/builtin-gaokao/assets/{png,svg}（安装包 File /r
static 自动打包），题目 HTML 中只写入站内绝对引用。
"""
import gzip
import os
import re
import sqlite3
import threading
from html import escape
from pathlib import Path

from flask import current_app

from app.extensions import db
from app.models import (BuiltinBankSubject, GaokaoFigure, GaokaoKp,
                        GaokaoOption, GaokaoPaper, GaokaoQuestion,
                        GaokaoQuestionFigure, GaokaoQuestionKp)

_STATE_KEY = 'gaokao_import_state'
_VERSION_KEY = 'gaokao_import_version'
# 导入内容版本：解析/图形映射规则变化时递增，已安装实例启动后会自动重导
_IMPORT_VERSION = '21'
_IMPORT_LOCK = threading.Lock()
_IMPORT_THREAD = None

_SOURCE_ROOT = os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), 'builtin-gaokao')
_SOURCE_GZ = os.path.join(_SOURCE_ROOT, 'gaokao.db.gz')
_PROJECT_ROOT = os.path.dirname(_SOURCE_ROOT)
_STATIC_SVG_ROOT = os.path.join(
    _PROJECT_ROOT, 'static', 'builtin-gaokao', 'assets', 'svg')
_CACHE_DB = os.path.join(os.path.dirname(os.path.dirname(
    os.path.dirname(os.path.abspath(__file__)))), 'data', 'cache',
    'gaokao_import.db')

_ASSET_BASE = '/static/builtin-gaokao/assets'
_IMAGE_RE = re.compile(
    r'<img\b[^>]*src\s*=\s*["\']([^"\']+)["\'][^>]*>', re.I)
_FIGURE_DECLARE_RE = re.compile(
    r'\\FigureLayoutDeclare\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}')
_ANSWER_LETTER_RE = re.compile(r'([A-D])')
_CHOICE_TYPES = ('single_choice', 'multi_choice')
# 源数据缺少图形时的占位提示（不再把 [图] 原样漏到页面）
_MISSING_FIG_HTML = '<span class="fig-missing text-muted">（图略）</span>'


def _default_score(qtype, score):
    """源数据分值缺失（None/0/非正数）时按高考数学题型给默认分。

    内置包实测约 45% 题目缺分值（直接组卷会出现大量 0 分题，试卷满分
    失真）。默认：单选/多选/填空 5 分，解答 12 分。
    """
    try:
        v = float(score or 0)
    except (TypeError, ValueError):
        v = 0.0
    if v > 0:
        return v
    if qtype in ('single_choice', 'multi_choice', 'fill_blank'):
        return 5.0
    if qtype in ('free_response', 'proof'):
        return 12.0
    return 0.0
# site 成品里残留的排版声明：[图$]{宽}{偏移} [$图] / [$图$]{...}
_LAYOUT_FIG_RE = re.compile(
    r'\[\$?图\$?\](?:\{[^{}]*\}\s*){1,4}(?:\[\$?图\$?\])?')
_WIDTH_SPEC_RE = re.compile(
    r'\$\{[0-9.]+(?:cm|mm|pt|bp)\}\{([^{}]*)\}\$')
_EMPTY_WIDTH_RE = re.compile(r'\$\{[0-9.]+(?:cm|mm|pt|bp)\}\$')


def _normalize_figure_markers(html):
    """清理 [图$]{...} [$图] 等排版残留，统一成单个 [图] 占位。"""
    text = _LAYOUT_FIG_RE.sub('[图]', html or '')
    text = re.sub(r'\[\$?图\$?\]', '[图]', text)
    # tabular 列宽声明被误当成公式：${0.8cm}{1}$ → $1$，空列宽删除
    text = _WIDTH_SPEC_RE.sub(
        lambda m: '$' + m.group(1).strip() + '$', text)
    text = _EMPTY_WIDTH_RE.sub('', text)
    text = re.sub(r'\$\s*=0pt(?:\s*=0pt)*\s*', '', text)
    text = re.sub(r'\$\{\s*=0pt\s*\}\$', '', text)
    text = re.sub(r'(?:\s*=0pt)+\s*', ' ', text)
    return re.sub(r'(?:\[图\]\s*){2,}', '[图]', text)


def import_state():
    """当前导入状态：pending / importing / done / failed:消息。"""
    from app.models import SystemConfig
    return SystemConfig.get(_STATE_KEY) or 'pending'


def bank_counts():
    """内置题库当前计数（题目/试卷/选项/知识点/图）。"""
    try:
        return {
            'questions': GaokaoQuestion.query.count(),
            'papers': GaokaoPaper.query.count(),
            'options': GaokaoOption.query.count(),
            'kps': GaokaoKp.query.count(),
            'figures': GaokaoFigure.query.count(),
        }
    except Exception:
        return {'questions': 0, 'papers': 0, 'options': 0,
                'kps': 0, 'figures': 0}


def _png_url(path):
    """SQLite 里的 png_path → 站内静态 URL。"""
    if not path:
        return ''
    name = os.path.basename(str(path).replace('\\', '/'))
    if not name:
        return ''
    return f'{_ASSET_BASE}/png/{name}'


def _extract_answer_letters(text):
    letters = _ANSWER_LETTER_RE.findall(text or '')
    return letters


def _svg_from_path(svg_path):
    """svg_path（data/assets/svg/...）→ 站内静态文件内容。"""
    if not svg_path:
        return ''
    norm = str(svg_path).replace('\\', '/')
    marker = 'data/assets/svg/'
    if marker in norm:
        rel = norm.split(marker, 1)[1]
    elif 'curated' in norm:
        rel = 'curated/' + os.path.basename(norm)
    else:
        rel = os.path.basename(norm)
    local = os.path.join(_STATIC_SVG_ROOT, *rel.split('/'))
    try:
        with open(local, encoding='utf-8') as handle:
            text = handle.read()
    except OSError:
        return ''
    match = re.search(r'<svg\b.*?</svg>', text, re.S)
    return match.group(0) if match else ''


def _figure_block(fig):
    """figure 行 → 内嵌 SVG（优先）或 PNG <figure> 块。"""
    svg = (fig.get('svg') or '').strip()
    if not svg.startswith('<svg'):
        svg = _svg_from_path(fig.get('svg_path'))
    if svg:
        return f'<figure class="figbox">{svg}</figure>'
    url = _png_url(fig.get('png_path'))
    if not url:
        return ''
    return (f'<figure class="figbox"><img src="{escape(url, quote=True)}" '
            f'class="img-fluid" alt="题目配图"></figure>')


def _figure_belongs(fig_geo, page_from, page_to, qbox):
    """用版面坐标过滤跨栏/邻题的误关联图。

    源库按页面提取图形，偶尔把相邻栏的图挂到本题；有题目与图形
    bbox 时按同页、横向同栏、纵向邻近三项校验，缺失坐标则保留。
    """
    if not fig_geo or None in fig_geo:
        return True
    if not qbox or None in qbox:
        return True
    fpage, fx0, fy0, fx1, fy1 = fig_geo
    if page_from and fpage and not (
            page_from <= fpage <= (page_to or page_from)):
        return False
    qx0, qy0, qx1, qy1 = qbox
    if not (fx0 <= qx1 + 24 and fx1 >= qx0 - 24):
        return False
    if not (fy0 <= qy1 + 160 and fy1 >= qy0 - 160):
        return False
    return True


def _mentions_figure(text, opt_texts=()):
    """题干/选项是否引用图形；无引用时过滤挂错的邻题图。"""
    plain = re.sub(r'<[^>]+>', '', text or '')
    if '图' in plain or '[图]' in plain:
        return True
    return any('[图]' in (content or '') for content in opt_texts)


def _pick_option_fids(fids, count, fig_info):
    """图数多于选项空位时，优先选带坐标/文字标签的完整图。

    源库会从同一栏里多检出相邻题的图或曲线碎片；选项图通常是带
    x/y/O 等标签的完整坐标系，碎片往往 text_labels 为空。
    """
    if len(fids) <= count:
        return list(fids)

    def labeled(fid):
        labels = (fig_info.get(fid) or {}).get('text_labels') or ''
        return labels.strip() not in ('', '[]')

    chosen = [fid for fid in fids if labeled(fid)]
    chosen += [fid for fid in fids if fid not in chosen]
    chosen = set(chosen[:count])
    return [fid for fid in fids if fid in chosen]


def _fill_placeholders(text, blocks):
    """按顺序把 [图] 替换为图形块，剩余占位符标记为（图略）。"""
    used = 0
    for block in blocks:
        if '[图]' not in text:
            break
        text = text.replace('[图]', block, 1)
        used += 1
    return text.replace('[图]', _MISSING_FIG_HTML), used


def _fill_options(opt_texts, blocks):
    """按选项顺序填充 [图]，返回 (新选项文本, 未使用的图)。"""
    remaining = list(blocks)
    result = []
    for text in opt_texts:
        while '[图]' in text and remaining:
            text = text.replace('[图]', remaining.pop(0), 1)
        result.append(text.replace('[图]', _MISSING_FIG_HTML))
    return result, remaining


def _fix_stem_html(html, figure_blocks):
    """回退分支：替换 [图] 占位符并移除 \\FigureLayoutDeclare 指令。

    图多于占位符时追加到末尾；无占位符但有图时统一追加。
    """
    text = _FIGURE_DECLARE_RE.sub('', html or '')
    had_placeholder = '[图]' in text
    text, used = _fill_placeholders(text, figure_blocks)
    if figure_blocks and (not had_placeholder or used < len(figure_blocks)):
        text += ''.join(figure_blocks[used:] if had_placeholder
                        else figure_blocks)
    return text


def _batch_insert(model, rows, batch=500):
    """SQLAlchemy Core 批量插入（分块，避免单语句过大）。"""
    if not rows:
        return 0
    table = model.__table__
    total = 0
    for start in range(0, len(rows), batch):
        db.session.execute(table.insert(), rows[start:start + batch])
        total += len(rows[start:start + batch])
    db.session.commit()
    return total


_SITE_DIR = os.path.join(_SOURCE_ROOT, 'site', 'papers')

_SECTION_RE = re.compile(r'<section class="q" id="q\d+">')
_OPTS_RE = re.compile(r'<ul class="opts">(.*?)</ul>', re.S)
_OPT_LI_RE = re.compile(r'<li><b>([A-Z])</b><span>(.*?)</span></li>', re.S)
_FIG_RE = re.compile(r'<figure\b.*?</figure>', re.S)
# site 成品图注里的重建流水线标记，不是题目内容
_META_FIGCAPTION_RE = re.compile(
    r'<figcaption[^>]*>\s*SVG\s*矢量重建[^<]*</figcaption>', re.I | re.S)
_DIV_TAG_RE = re.compile(r'<(/?)div\b[^>]*>', re.I)
_ANSWER_START_RE = re.compile(
    r'<ul class="opts">|<div\b[^>]*class\s*=\s*["\'][^"\']*\banswer\b[^"\']*["\']',
    re.I)


def _extract_div(html, class_name):
    """提取第一个 class 命中 div 的内部 HTML（按嵌套深度配对，避免截断）。

    站点成品题干/解析里会嵌套 tblwrap、math-block 等 div；非贪婪
    `.*?</div>` 会在第一个内层 div 处截断，丢掉后续小问/解析内容。
    """
    pattern = re.compile(
        r'<div\b[^>]*class\s*=\s*["\'][^"\']*\b'
        + re.escape(class_name) + r'\b[^"\']*["\'][^>]*>', re.I)
    match = pattern.search(html)
    if not match:
        return None, html
    depth = 1
    for tag in _DIV_TAG_RE.finditer(html, match.end()):
        if tag.group(1):
            depth -= 1
            if depth == 0:
                return html[match.end():tag.start()], html[tag.end():]
        else:
            depth += 1
    return html[match.end():], ''


def parse_site_paper(path):
    """解析 site 成品试卷页，返回按卷内顺序的题目列表。

    site 成品是人工校对后的权威渲染：题干已完成 circlelist→li 列表、
    填空宏→\\underline、FigureLayoutDeclare→内嵌 SVG 图形（图与题
    天然对应）。逐题返回：
      stem(含嵌套表格/列表，不含内嵌图形) / figures / opts / answer / sol
    """
    text = Path(path).read_text(encoding='utf-8') if isinstance(path, (str, os.PathLike)) else path
    if not isinstance(text, str):
        text = text.decode('utf-8', 'replace')
    items = []
    for sec in _SECTION_RE.split(text)[1:]:
        item = {'stem': '', 'figures': [], 'opts': [],
                'answer': '', 'sol': ''}
        stem, remainder = _extract_div(sec, 'stem')
        if stem is None:
            items.append(item)
            continue
        item['stem'] = stem
        # 题干 div 之后的图（site 将题目配图放在 stem 与选项/答案之间）
        m = _ANSWER_START_RE.search(remainder)
        gap = remainder[:m.start()] if m else remainder
        item['figures'] = [
            _META_FIGCAPTION_RE.sub('', figure)
            for figure in _FIG_RE.findall(gap)]
        m = _OPTS_RE.search(sec)
        if m:
            item['opts'] = _OPT_LI_RE.findall(m.group(1))
        answer, _ = _extract_div(sec, 'answer')
        if answer is not None:
            atext, _ = _extract_div(answer, 'atext')
            if atext is not None:
                item['answer'] = atext.strip()
            sol, _ = _extract_div(answer, 'sol')
            if sol is not None:
                sol = re.sub(r'^\s*<h4>\s*解题过程\s*</h4>', '', sol,
                             count=1)
                item['sol'] = sol.strip()
        items.append(item)
    return items


def _run_import():
    """后台导入主体（独立线程内调用）。

    数据源双通道：
    - builtin-gaokao/gaokao.db.gz：试卷元数据、题型/分值/难度、来源标签、
      知识点与题-知识点关联；
    - builtin-gaokao/site/papers/<code>.html：人工校对的题干（含内嵌
      SVG 图形）、选项、答案与解析——避免原始 stem_html 里的
      circlelist/填空宏/FigureLayoutDeclare 等渲染指令混入。
    """
    from pathlib import Path as _Path
    from app.models import SystemConfig
    SystemConfig.set(_STATE_KEY, 'importing')
    db.session.commit()
    try:
        os.makedirs(os.path.dirname(_CACHE_DB), exist_ok=True)
        with gzip.open(_SOURCE_GZ, 'rb') as src, open(_CACHE_DB, 'wb') as dst:
            dst.write(src.read())
        src_db = sqlite3.connect(f'file:{_CACHE_DB}?mode=ro', uri=True)
        cur = src_db.cursor()

        # 已导入过（done 但被手动重试/或半途中断）时清空重来，保证幂等。
        for model in (GaokaoQuestionFigure, GaokaoQuestionKp, GaokaoOption,
                      GaokaoQuestion, GaokaoFigure, GaokaoKp, GaokaoPaper):
            db.session.execute(model.__table__.delete())
        db.session.commit()

        papers = [dict(id=r[0], code=r[1], exam_type=r[2], year=r[3],
                       region=r[4], paper_name=r[5], track=r[6])
                  for r in cur.execute(
                      'SELECT id, code, exam_type, year, region, paper_name,'
                      ' track FROM paper')]
        _batch_insert(GaokaoPaper, papers)

        # site 成品按卷解析（<code>.html），缺失的卷回退 db 原文
        site_map = {}
        site_root = _Path(_SITE_DIR)
        if site_root.is_dir():
            for site_file in site_root.glob('*.html'):
                site_map[site_file.stem] = parse_site_paper(site_file)

        db_questions = {r[0]: r for r in cur.execute(
            'SELECT q.id, q.paper_id, q.seq, q.section, q.qtype,'
            ' q.stem_text, q.stem_html, q.option_count, q.score,'
            ' q.difficulty, qs.source_no, qs.source_label,'
            ' q.page_from, q.page_to, q.bbox_x0, q.bbox_y0,'
            ' q.bbox_x1, q.bbox_y1'
            ' FROM question q LEFT JOIN question_source qs'
            ' ON qs.question_id = q.id ORDER BY q.id')}
        db_options = {}
        for r in cur.execute('SELECT question_id, label, content, is_correct'
                             ' FROM question_option ORDER BY label'):
            db_options.setdefault(r[0], []).append(
                dict(label=r[1], content=r[2], is_correct=r[3]))
        db_answers = {r[0]: (r[1] or '', r[2] or '')
                      for r in cur.execute(
                          'SELECT question_id, answer_text, solution_text'
                          ' FROM answer')}
        db_q_figures = {}
        fig_geo = {}
        fig_role = {}
        for r in cur.execute(
                'SELECT qf.question_id, qf.figure_id, qf.role, f.page_no,'
                ' f.bbox_x0, f.bbox_y0, f.bbox_x1, f.bbox_y1'
                ' FROM question_figure qf JOIN figure f'
                ' ON f.id = qf.figure_id'
                ' ORDER BY qf.question_id, qf.order_index'):
            db_q_figures.setdefault(r[0], []).append(r[1])
            fig_role[r[1]] = (r[2] or 'stem').lower()
            fig_geo[r[1]] = r[3:]
        fig_info = {r[0]: {'svg': r[1], 'png_path': r[2],
                           'text_labels': r[3], 'svg_path': r[4]}
                    for r in cur.execute(
                        'SELECT id, svg, png_path, text_labels, svg_path'
                        ' FROM figure')}

        # 每卷的 site 题目按卷内顺序对应 seq
        by_paper = {}
        for gid, row in db_questions.items():
            by_paper.setdefault(row[1], []).append(gid)
        questions = []
        options = []
        site_used = 0
        for paper in papers:
            gids = sorted(by_paper.get(paper['id'], []),
                          key=lambda g: db_questions[g][2])
            site_items = site_map.get(paper['code'])
            for index, gid in enumerate(gids):
                row = db_questions[gid]
                _, paper_id, seq, section, qtype, stem_text, stem_html, \
                    option_count, score, difficulty, source_no, \
                    source_label, page_from, page_to, qx0, qy0, qx1, qy1 = row
                answer_text, solution_text = db_answers.get(gid, ('', ''))
                opt_rows = db_options.get(gid, [])
                item = (site_items[index]
                        if site_items is not None and index < len(site_items)
                        else None)
                ref_text = item['stem'] if item and item['stem'] else stem_text
                ref_opts = ([content for _, content in item['opts']]
                            if item else [])
                references_figure = _mentions_figure(ref_text, ref_opts)
                fids = [
                    fid for fid in db_q_figures.get(gid, [])
                    if references_figure and
                    _figure_belongs(fig_geo.get(fid), page_from, page_to,
                                    (qx0, qy0, qx1, qy1))]
                fig_blocks = [_figure_block(fig_info[fid]) for fid in fids]
                fig_blocks = [block for block in fig_blocks if block]
                role_option_ids = [fid for fid in fids
                                   if fig_role.get(fid) == 'option']
                role_stem_ids = [fid for fid in fids
                                 if fig_role.get(fid) != 'option']
                if item is not None and item['stem']:
                    site_used += 1
                    stem_html = _normalize_figure_markers(item['stem'])
                    opt_texts = [
                        _normalize_figure_markers(content)
                        for _, content in item['opts']]
                    stem_ph = stem_html.count('[图]')
                    opt_ph = sum(text.count('[图]') for text in opt_texts)
                    site_figures = (item['figures'] if references_figure
                                    else [])
                    if site_figures:
                        # site 已把配图放在题干之后，占位符只是锚点
                        stem_html = stem_html.replace('[图]', '')
                        if opt_ph and opt_ph == len(fig_blocks):
                            opt_texts, _ = _fill_options(opt_texts,
                                                         fig_blocks)
                        else:
                            opt_texts = [
                                text.replace('[图]', _MISSING_FIG_HTML)
                                for text in opt_texts]
                        stem_html += ''.join(site_figures)
                    elif (role_option_ids and opt_ph
                          and len(role_option_ids) == opt_ph):
                        # 校对库 TikZ 已标注 stem/option，按角色直接配对
                        stem_blocks = [
                            _figure_block(fig_info[fid])
                            for fid in role_stem_ids]
                        stem_blocks = [b for b in stem_blocks if b]
                        opt_blocks = [
                            _figure_block(fig_info[fid])
                            for fid in role_option_ids]
                        opt_blocks = [b for b in opt_blocks if b]
                        if stem_blocks:
                            stem_html, used = _fill_placeholders(
                                stem_html, stem_blocks)
                            if used < len(stem_blocks):
                                stem_html += ''.join(stem_blocks[used:])
                        elif stem_ph:
                            stem_html = stem_html.replace(
                                '[图]', _MISSING_FIG_HTML)
                        opt_texts, _ = _fill_options(opt_texts, opt_blocks)
                    elif fig_blocks and stem_ph + opt_ph == len(fig_blocks):
                        # 题干/选项占位符总数与配图数一致：按出现顺序对应
                        stem_html, used = _fill_placeholders(stem_html,
                                                             fig_blocks)
                        opt_texts, _ = _fill_options(opt_texts,
                                                     fig_blocks[used:])
                    elif fig_blocks and opt_ph == len(fig_blocks):
                        # 题干图缺失，但选项图数目吻合：只填选项
                        stem_html = stem_html.replace(
                            '[图]', _MISSING_FIG_HTML)
                        opt_texts, _ = _fill_options(opt_texts, fig_blocks)
                    elif (fig_blocks and stem_ph and opt_ph
                          and len(fig_blocks) > stem_ph + opt_ph):
                        # 题干图在上、选项图在下：按纵向位置拆分，避免把
                        # 题干三视图/棱柱图误塞进 A–D
                        def fig_y(fid):
                            geo = fig_geo.get(fid)
                            return geo[2] if geo and geo[2] is not None else 0

                        by_y = sorted(fids, key=fig_y, reverse=True)
                        opt_ids = set(by_y[:opt_ph])
                        stem_ids = set(fids) - opt_ids
                        stem_blocks = [
                            _figure_block(fig_info[fid]) for fid in fids
                            if fid in stem_ids]
                        stem_blocks = [b for b in stem_blocks if b]
                        opt_blocks = [
                            _figure_block(fig_info[fid]) for fid in fids
                            if fid in opt_ids]
                        opt_blocks = [b for b in opt_blocks if b]
                        stem_html, used = _fill_placeholders(
                            stem_html, stem_blocks)
                        if used < len(stem_blocks):
                            stem_html += ''.join(stem_blocks[used:])
                        opt_texts, _ = _fill_options(opt_texts, opt_blocks)
                    elif fig_blocks and opt_ph and len(fig_blocks) > opt_ph:
                        # 选项图多检出了碎片/邻题图：优先选带标签的完整图
                        selected = _pick_option_fids(fids, opt_ph, fig_info)
                        chosen = [_figure_block(fig_info[fid])
                                  for fid in selected]
                        chosen = [block for block in chosen if block]
                        if stem_ph:
                            stem_html = stem_html.replace(
                                '[图]', _MISSING_FIG_HTML)
                        opt_texts, _ = _fill_options(opt_texts, chosen)
                    elif stem_ph and not opt_ph:
                        # 题干占位：逐张填入，多出的图追加到题干末尾
                        stem_html, used = _fill_placeholders(stem_html,
                                                             fig_blocks)
                        if used < len(fig_blocks):
                            stem_html += ''.join(fig_blocks[used:])
                    elif fig_blocks and not stem_ph and not opt_ph:
                        stem_html += ''.join(fig_blocks)
                    else:
                        # 图数无法与空位一一对应：不猜测位置，但图形仍
                        # 展示在题干之后，避免整题丢图
                        stem_html = stem_html.replace(
                            '[图]', _MISSING_FIG_HTML)
                        opt_texts = [
                            text.replace('[图]', _MISSING_FIG_HTML)
                            for text in opt_texts]
                        if fig_blocks:
                            stem_html += ''.join(fig_blocks)
                    if item['opts']:
                        opt_rows = [
                            dict(label=label, content=content,
                                 is_correct=None)
                            for (label, _), content
                            in zip(item['opts'], opt_texts)]
                    if item['answer']:
                        answer_text = item['answer']
                    if item['sol']:
                        solution_text = item['sol']
                else:
                    stem_html = _normalize_figure_markers(
                        _fix_stem_html(stem_html, fig_blocks))
                answer_text = _normalize_figure_markers(
                    _META_FIGCAPTION_RE.sub('', answer_text or '')
                ).replace('[图]', _MISSING_FIG_HTML)
                solution_text = _normalize_figure_markers(
                    _META_FIGCAPTION_RE.sub('', solution_text or '')
                ).replace('[图]', _MISSING_FIG_HTML)
                stem_html = _normalize_figure_markers(
                    _META_FIGCAPTION_RE.sub('', stem_html or ''))
                # 题干末尾的 [图] 若只是选项图锚点（选项图已齐全、题干无图），
                # 不再显示“图略”
                if (_MISSING_FIG_HTML in stem_html and '<figure' not in stem_html
                        and opt_rows
                        and all('<figure' in (opt['content'] or '')
                                for opt in opt_rows)):
                    stem_html = stem_html.replace(_MISSING_FIG_HTML, '')
                questions.append(dict(
                    id=gid, paper_id=paper_id, seq=seq, section=section,
                    qtype=qtype, stem_text=stem_text, stem_html=stem_html,
                    option_count=option_count or 0,
                    score=_default_score(qtype, score),
                    difficulty=difficulty, source_no=source_no,
                    source_label=source_label,
                    answer_text=answer_text, solution_text=solution_text))
                for opt in opt_rows:
                    options.append(dict(
                        question_id=gid, label=opt['label'],
                        content=(opt['content'] or '').replace(
                            '[图]', _MISSING_FIG_HTML),
                        is_correct=opt['is_correct']))
        _batch_insert(GaokaoQuestion, questions)
        _batch_insert(GaokaoOption, options)

        kps = [dict(id=r[0], code=r[1], name=r[2], parent_id=r[3],
                    level=r[4], path=r[5])
               for r in cur.execute('SELECT id, code, name, parent_id, level,'
                                    ' path FROM knowledge_point')]
        _batch_insert(GaokaoKp, kps)

        q_kps = [dict(question_id=r[0], kp_id=r[1], weight=r[2],
                      is_primary=bool(r[3]))
                 for r in cur.execute('SELECT question_id, kp_id, weight,'
                                      ' is_primary FROM question_knowledge')]
        _batch_insert(GaokaoQuestionKp, q_kps, batch=1000)

        try:
            refreshed = refresh_question_copies()
        except Exception:  # noqa: BLE001
            db.session.rollback()
            refreshed = 0
            current_app.logger.warning(
                '同步内置题副本失败（题库导入不受影响）', exc_info=True)
        src_db.close()
        try:
            os.remove(_CACHE_DB)
        except OSError:
            pass
        SystemConfig.set(_STATE_KEY, 'done')
        SystemConfig.set(_VERSION_KEY, _IMPORT_VERSION)
        db.session.commit()
        current_app.logger.info(
            '内置高考题库导入完成：%d 题 / %d 卷（site 成品 %d 题，'
            '同步副本 %d 题）',
            len(questions), len(papers), site_used, refreshed)
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        # system_config.value 仅 500 字符，超长异常会连状态都写不进去
        message = f'failed:{exc}'[:480]
        SystemConfig.set(_STATE_KEY, message)
        db.session.commit()
        current_app.logger.error('内置高考题库导入失败: %s', exc,
                                 exc_info=True)


def schedule_import(app):
    """应用启动时安排后台导入（幂等；内容版本一致才跳过）。"""
    if os.environ.get('ITSTUDY_SKIP_GAOKAO_IMPORT') == '1':
        return
    from app.models import SystemConfig
    if not os.path.isfile(_SOURCE_GZ):
        with app.app_context():
            state = import_state()
            version = SystemConfig.get(_VERSION_KEY) or '1'
            if state != 'done' or version != _IMPORT_VERSION:
                SystemConfig.set(_STATE_KEY, 'failed:缺少数据源 '
                                            'builtin-gaokao/gaokao.db.gz')
                db.session.commit()
        return
    with app.app_context():
        state = import_state()
        version = SystemConfig.get(_VERSION_KEY) or '1'
        if state == 'importing':
            return
        if state == 'done' and version == _IMPORT_VERSION:
            return
    global _IMPORT_THREAD
    with _IMPORT_LOCK:
        if _IMPORT_THREAD and _IMPORT_THREAD.is_alive():
            return
        _IMPORT_THREAD = threading.Thread(
            target=_import_in_context, args=(app,), daemon=True,
            name='gaokao-bank-import')
        _IMPORT_THREAD.start()


def _import_in_context(app):
    with app.app_context():
        _run_import()


def retry_import():
    """管理端手动重试：后台线程执行，返回是否已启动。"""
    from app.models import SystemConfig
    if not os.path.isfile(_SOURCE_GZ):
        SystemConfig.set(_STATE_KEY,
                         'failed:缺少数据源 builtin-gaokao/gaokao.db.gz')
        db.session.commit()
        return False
    if import_state() == 'importing':
        return False
    global _IMPORT_THREAD
    with _IMPORT_LOCK:
        if _IMPORT_THREAD and _IMPORT_THREAD.is_alive():
            return False
        app = current_app._get_current_object()
        _IMPORT_THREAD = threading.Thread(
            target=_import_in_context, args=(app,), daemon=True,
            name='gaokao-bank-import')
        _IMPORT_THREAD.start()
    return True


def question_payload(q):
    """内置题 → 复制到 Question 表的数据（供教师组卷）。

    题干为 site 成品（已含内嵌 SVG 图形、列表/填空渲染），原样复制，
    保证组卷预览/考试渲染与原卷一致。选项内容中的竖线转义为实体，
    避免与 ``|`` 选项分隔符冲突（如 $|x|$）。
    """
    option_rows = (GaokaoOption.query.filter_by(question_id=q.id)
                   .order_by(GaokaoOption.label).all())

    def pipe_safe(text):
        return (text or '').replace('|', '&#124;')

    options_text = '|'.join(
        f'{row.label}.{pipe_safe(row.content)}' for row in option_rows)
    answer = ''
    if q.qtype in _CHOICE_TYPES:
        letters = _extract_answer_letters(q.answer_text)
        if letters:
            answer = letters[0] if len(letters) == 1 else ''.join(
                sorted(set(letters)))
        else:
            correct = [row.label for row in option_rows if row.is_correct]
            answer = ''.join(correct) if correct else ''
    else:
        answer = (q.answer_text or '').strip()
    return {
        'content': q.stem_html or q.stem_text or '',
        'options': options_text,
        'answer': answer,
        'score': q.score or 0,
        'analysis': q.solution_text or '',
        'background': q.source_label or '',
    }


def refresh_question_copies(source_id=None):
    """题库重导/管理员修订后同步已组卷的内置题副本（保留分值/题型与成绩）。

    source_id 指定时只同步该来源题；不传则全量同步（重导场景）。
    """
    from app.models import Question
    query = Question.query.filter(Question.gaokao_source_id.isnot(None))
    if source_id is not None:
        query = query.filter(Question.gaokao_source_id == source_id)
    copies = query.all()
    updated = 0
    for copy in copies:
        src = db.session.get(GaokaoQuestion, copy.gaokao_source_id)
        if not src:
            continue
        payload = question_payload(src)
        copy.content = payload['content']
        copy.options = payload['options']
        copy.answer = payload['answer']
        copy.analysis = payload['analysis']
        updated += 1
    db.session.commit()
    return updated


def granted_subject_ids():
    """当前授权学科 id 集合。"""
    return {row.subject_id for row in BuiltinBankSubject.query.all()}


def set_grants(subject_ids):
    """管理员保存授权学科（整体替换）。"""
    BuiltinBankSubject.query.delete()
    for sid in subject_ids:
        db.session.add(BuiltinBankSubject(subject_id=sid))
    db.session.commit()


def teacher_can_use_bank(teacher_id):
    """教师是否可使用内置题库：任教学科命中任一授权学科。"""
    if not teacher_id:
        return False
    from app.services.resource_access import teacher_subject_ids
    granted = granted_subject_ids()
    if not granted:
        return False
    return bool(teacher_subject_ids(teacher_id) & granted)


_QTYPE_CN = {
    'single': '单选题', 'multiple': '多选题', 'judge': '判断题',
    'fill': '填空题', 'short_answer': '简答题',
    'python_fill': 'Python填空题', 'comprehensive': '综合题', 'link': '外链题',
}


def export_exam_paper(exam, questions, fmt):
    """导出教师试卷为 HTML 或 Markdown。

    questions: [(question, 题号)]（exam_questions_ordered 输出）。
    公式保留 $...$ LaTeX；HTML 版引用站内 KaTeX 静态资源渲染。
    """
    if fmt not in ('html', 'md'):
        raise ValueError(f'不支持的导出格式: {fmt}')
    font = exam.paper_font or '宋体'
    font_size = exam.paper_font_size or '12pt'
    font_style = exam.paper_font_style or 'normal'
    align = exam.paper_align or 'left'
    title_font = exam.paper_title_font or font
    title_size = exam.paper_title_font_size or '20pt'
    title_style = exam.paper_title_font_style or 'bold'
    title_align = exam.paper_title_align or 'center'
    show_answers = exam.paper_show_answers is not False
    show_analysis = exam.paper_show_analysis is not False
    header = exam.paper_header or ''
    footer = exam.paper_footer or ''
    font_weight = '700' if font_style in ('bold', 'bolditalic') else '400'
    font_italic = 'italic' if font_style in ('italic', 'bolditalic') else 'normal'
    title_weight = '700' if title_style in ('bold', 'bolditalic') else '400'
    title_italic = 'italic' if title_style in ('italic', 'bolditalic') else 'normal'
    total = round(sum(q.score or 0 for q, _ in questions), 2)

    def q_body(q):
        return q.content or ''

    if fmt == 'md':
        import re as _re
        from html import unescape as _unescape

        def md_cell(cell):
            cell = _re.sub(r'<figure\b.*?</figure>', '（图）', cell,
                           flags=_re.S | _re.I)
            cell = _re.sub(r'<[^>]+>', '', cell)
            cell = _unescape(cell).strip()
            # Markdown 表格分隔符与 LaTeX 绝对值竖线冲突，用实体保留
            return _re.sub(r'\s+', ' ', cell).replace('|', '&#124;')

        def md_table(match):
            rows = []
            for tr in _re.findall(r'<tr\b.*?</tr>', match.group(0),
                                  _re.S | _re.I):
                cells = _re.findall(r'<t[dh]\b[^>]*>(.*?)</t[dh]>', tr,
                                    _re.S | _re.I)
                rows.append([md_cell(cell) for cell in cells])
            rows = [row for row in rows if any(row)]
            if not rows:
                return ''
            width = max(len(row) for row in rows)
            rows = [row + [''] * (width - len(row)) for row in rows]
            lines = ['| ' + ' | '.join(rows[0]) + ' |',
                     '| ' + ' | '.join(['---'] * width) + ' |']
            lines.extend('| ' + ' | '.join(row) + ' |' for row in rows[1:])
            return '\n' + '\n'.join(lines) + '\n'

        def md_text(value):
            """导出 Markdown 时把站内 HTML 排版转为纯文本，避免标签入稿。"""
            text = str(value or '')
            text = _re.sub(r'<table\b.*?</table>', md_table, text,
                           flags=_re.S | _re.I)
            text = _re.sub(r'<figure\b.*?</figure>', '（图）', text,
                           flags=_re.S | _re.I)
            text = _re.sub(r'<br\s*/?>', '\n', text, flags=_re.I)
            text = _re.sub(r'<li\b[^>]*>', '- ', text, flags=_re.I)
            text = _re.sub(r'</(?:p|div|li|tr|h\d)>', '\n', text,
                           flags=_re.I)
            text = _re.sub(r'<[^>]+>', '', text)
            return _re.sub(r'\n{3,}', '\n\n', _unescape(text)).strip()

        lines = []
        if header:
            lines.append(f'> {header}')
        lines.append(f'# {exam.name}')
        lines.append('')
        lines.append(f'共 {len(questions)} 题 · 满分 {total} 分')
        lines.append('')
        for q, seq in questions:
            lines.append(f'## 第 {seq} 题（{_QTYPE_CN.get(q.question_type, q.question_type)}，{q.score} 分）')
            lines.append('')
            lines.append(md_text(q_body(q)))
            if q.options:
                lines.append('')
                for opt in (q.sorted_options or '').split('|'):
                    lines.append(f'- {md_text(opt)}')
            if (show_answers and q.answer) or (show_analysis and q.analysis):
                lines.append('')
                lines.append('<details>')
                lines.append('<summary>答案与解析</summary>')
                lines.append('')
                if show_answers and q.answer:
                    lines.append(f'**答案：** {md_text(q.answer)}')
                    lines.append('')
                if show_analysis and q.analysis:
                    lines.append(md_text(q.analysis))
                    lines.append('')
                lines.append('</details>')
            lines.append('')
        if footer:
            lines.append('---')
            lines.append('')
            lines.append(footer)
        return '\n'.join(lines)

    from app.filters import sanitize_rich_text
    q_html = []
    for q, seq in questions:
        parts = ['<div class="q-item">']
        parts.append(
            f'<div class="q-head"><span class="q-num">第 {seq} 题</span>'
            f'<span class="q-type">（{_QTYPE_CN.get(q.question_type, q.question_type)}'
            f'，{q.score} 分）</span></div>')
        parts.append(
            f'<div class="q-body">{sanitize_rich_text(q_body(q))}</div>')
        if q.options:
            opts = ''.join(
                f'<div class="q-opt">{sanitize_rich_text(opt)}</div>'
                for opt in (q.sorted_options or '').split('|'))
            parts.append(f'<div class="q-opts">{opts}</div>')
        if (show_answers and q.answer) or (show_analysis and q.analysis):
            parts.append(
                '<details><summary>答案与解析</summary>'
                + (f'<div class="q-sol"><strong>答案：</strong>'
                   f'{sanitize_rich_text(q.answer)}</div>'
                   if show_answers and q.answer else '')
                + (f'<div class="q-sol">{sanitize_rich_text(q.analysis)}'
                   f'</div>' if show_analysis and q.analysis else '')
                + '</details>')
        parts.append('</div>')
        q_html.append('\n'.join(parts))
    return f'''<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>{escape(exam.name)}</title>
<link rel="stylesheet" href="/static/katex/katex.min.css">
<style>
body {{ font-family: "{font}", SimSun, serif; font-size: {font_size};
  font-weight: {font_weight}; font-style: {font_italic};
  text-align: {align}; line-height: 1.9; max-width: 900px; margin: 24px auto; }}
.paper-header {{ text-align: center; border-bottom: 1px solid #999;
  padding-bottom: 8px; margin-bottom: 14px; }}
.paper-title {{ text-align: {title_align}; font-size: {title_size};
  font-weight: {title_weight}; font-style: {title_italic};
  font-family: "{title_font}", serif; margin-bottom: 6px; }}
.paper-meta {{ text-align: center; color: #666; margin-bottom: 16px; }}
.q-item {{ margin-bottom: 14px; }}
.q-head {{ display: flex; justify-content: space-between; margin-bottom: 2px; }}
.q-num {{ font-weight: 700; }}
.q-type {{ color: #666; }}
.q-opt {{ margin: 2px 0; }}
details summary {{ cursor: pointer; color: #0d6efd; }}
.q-sol {{ margin-top: 6px; }}
.paper-footer {{ text-align: center; border-top: 1px solid #999;
  padding-top: 8px; margin-top: 18px; }}
.tblwrap {{ overflow-x: auto; margin: 10px 0; }}
table.tbl {{ border-collapse: collapse; margin: 0 auto; max-width: 100%;
  font-size: .95em; }}
table.tbl td, table.tbl th {{ border: 1px solid #ccd2dc;
  padding: 3px 8px; text-align: center; vertical-align: middle;
  white-space: nowrap; }}
table.tbl th {{ background: #f2f4f8; font-weight: 600; }}
.figbox {{ margin: 12px 0; padding: 12px; text-align: center;
  background: #fbfcfd; border: 1px solid #eef0f4; border-radius: 9px; }}
.figbox svg, .figbox img {{ max-width: 100%; height: auto;
  max-height: 320px; }}
.figbox figcaption {{ margin-top: 8px; font-size: 11px; color: #8b93a1; }}
@media print {{
  .q-item, .figbox, table.tbl {{ break-inside: avoid; }}
}}
</style></head><body>
{('<div class="paper-header">' + escape(header) + '</div>') if header else ''}
<div class="paper-title">{escape(exam.name)}</div>
<div class="paper-meta">共 {len(questions)} 题 · 满分 {total} 分</div>
{chr(10).join(q_html)}
{('<div class="paper-footer">' + escape(footer) + '</div>') if footer else ''}
<script src="/static/katex/katex.min.js"></script>
<script src="/static/katex/contrib/auto-render.min.js"></script>
<script>
document.addEventListener('DOMContentLoaded', function () {{
  try {{ renderMathInElement(document.body, {{delimiters: [
    {{left: '$$', right: '$$', display: true}},
    {{left: '$', right: '$', display: false}}], throwOnError: false}}); }}
  catch (e) {{}}
}});
</script>
</body></html>'''
