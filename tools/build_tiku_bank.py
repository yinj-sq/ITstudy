# -*- coding: utf-8 -*-
"""开发机离线构建：从 1/tiku 读取试题、答案和插图，生成 builtin-it-tiku。"""

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections import Counter, defaultdict
from contextlib import contextmanager
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TIKU_DIR = ROOT / '1' / 'tiku'
OUT_DIR = ROOT / 'builtin-it-tiku'
QNO = re.compile(r'^【第(\d+)题】\s*')
SUB = re.compile(r'[（(]第(\d+)小题\s*([\d.]+)分\s*[,，]\s*([^)）]+)[)）]')
SAMPLE_SUB = re.compile(r'^[（(](\d+)[)）]\s*')
OPTION = re.compile(r'(?<![a-zA-Z0-9_])([A-HＡ-Ｈ])[ \t]*[.．、:：]')
IMAGE = re.compile(r'@@IMG:([A-Za-z0-9_./-]+)@@')
CIRCLES = '①②③④⑤⑥⑦⑧⑨⑩'
BLANK = re.compile('[' + CIRCLES + ']')
KINDS = {
    '选择题': 'single',
    '多选题': 'multiple',
    '判断': 'judge',
    '判断对错': 'judge',
    '填空': 'fill',
    '填空题': 'fill',
    '列表': 'fill',
}


@contextmanager
def word_document(path):
    import win32com.client

    word = win32com.client.DispatchEx('Word.Application')
    word.Visible = False
    word.DisplayAlerts = 0
    try:
        word.AutomationSecurity = 3  # 读取材料不执行文档宏
        doc = word.Documents.Open(str(path.resolve()), ReadOnly=True, AddToRecentFiles=False)
        try:
            yield doc
        finally:
            doc.Close(False)
    finally:
        try:
            word.Quit()
        except Exception:
            pass  # 部分本机 Word 兼容实现会在最后一个文档关闭时退出


class WordBlocks(HTMLParser):
    """按实际位置保留文字、图片和表格，不按文件名顺序猜图。"""

    def __init__(self, assets, output):
        super().__init__(convert_charrefs=True)
        self.assets = assets
        self.output = output
        self.blocks = []
        self.body = False
        self.spans = []
        self.paragraph = self.rows = self.row = self.cell = None

    def append(self, value):
        target = self.cell if self.cell is not None else self.paragraph
        if target is not None:
            target.append(value)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'body':
            self.body = True
        if not self.body:
            return
        if tag == 'span':
            self.spans.append(re.sub(r'\s+', '', attrs.get('style', '')).lower())
        elif tag == 'table':
            self.rows = []
        elif tag == 'tr' and self.rows is not None:
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell = []
        elif tag == 'p' and self.rows is None:
            self.paragraph = []
        elif tag == 'br':
            self.append('\n')
        elif tag == 'img' and not any(
            'position:absolute' in s and 'z-index:-1;' in s + ';' for s in self.spans
        ):
            src = self.assets / Path(attrs.get('src', '')).name
            if src.suffix.lower() not in ('.png', '.jpg', '.jpeg', '.gif', '.webp'):
                raise ValueError(f'不支持的题图：{src.name}')
            data = src.read_bytes()
            filename = hashlib.sha256(data).hexdigest() + src.suffix.lower()
            target = self.output / filename
            if not target.exists():
                target.write_bytes(data)
            self.append(f'@@IMG:{filename}@@')

    def handle_endtag(self, tag):
        if tag == 'body':
            self.body = False
        if not self.body:
            return
        if tag == 'span' and self.spans:
            self.spans.pop()
        elif tag == 'p' and self.cell is not None:
            self.cell.append('\n')
        elif tag == 'p' and self.paragraph is not None:
            line = ''.join(self.paragraph).strip()
            # 浮动图有时锚在题号之前；仍应归本题，不是上一题的末段。
            line = re.sub(r'^((?:@@IMG:[^@]+@@\s*)+)(【第\d+题】)', r'\2\1', line)
            self.blocks.append(line)
            self.paragraph = None
        elif tag in ('td', 'th') and self.cell is not None:
            self.row.append(''.join(self.cell).strip())
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == 'table' and self.rows is not None:
            self.blocks.append(self.rows)
            self.rows = None

    def handle_data(self, data):
        self.append(data.replace('\xa0', ' '))


def read_blocks(path, images):
    with tempfile.TemporaryDirectory(prefix='itstudy-word-') as tmp:
        html = Path(tmp) / 'out.html'
        with word_document(path) as doc:
            doc.SaveAs2(str(html), FileFormat=8)
        raw = html.read_bytes()
        match = re.search(rb'charset=["\']?([\w-]+)', raw[:2048], re.I)
        encoding = match[1].decode('ascii') if match else 'gb18030'
        parser = WordBlocks(html.with_suffix('.files'), images)
        parser.feed(raw.decode('gb18030' if encoding.lower() in ('gb2312', 'gbk') else encoding))
        parser.close()
        return parser.blocks


def split_groups(blocks, boundary):
    groups = []
    for block in blocks:
        if isinstance(block, str) and boundary(block):
            groups.append([])
        if groups and block:
            groups[-1].append(block)
    return groups


def rich(text):
    return IMAGE.sub(
        lambda m: f'<img src="{m[0]}" alt="题图" />', escape(text).replace('\n', '<br>')
    )


def build_table_html(rows):
    return (
        '<table class="table table-bordered table-sm">'
        + ''.join(
            '<tr>' + ''.join('<td>' + rich(c) + '</td>' for c in row) + '</tr>' for row in rows
        )
        + '</table>'
    )


def render(block):
    return rich(block) if isinstance(block, str) else build_table_html(block)


def normalize_dedup_key(html):
    # 仅折叠排版；保留图像指纹、大小写、小数点及表达式里的运算符。
    text = IMAGE.sub(lambda m: ' 图' + m[1] + ' ', html)
    text = unescape(re.sub(r'<[^>]*>', lambda m: m[0] if m[0].startswith('<img') else '', text))
    text = text.translate(str.maketrans('（），。；：？', '(),.;:?'))
    return re.sub(r'\s+', '', text).rstrip('.')


def _letters(raw):
    text = raw.upper().translate(str.maketrans('ＡＢＣＤＥＦＧＨ', 'ABCDEFGH'))
    text = re.sub(r'[\s、,，;&]+', '', text)
    if not re.fullmatch('[A-H]+', text):
        raise ValueError(f'选择题答案不是选项字母：{raw}')
    return ''.join(sorted(set(text)))


def parse_choice_answer(text):
    letters = _letters(re.split('[:：]', text, maxsplit=1)[-1])
    return letters, 'single' if len(letters) == 1 else 'multiple'


def split_option_line(text):
    matches = list(OPTION.finditer(text))
    starts = [m.start() for m in matches if m.start()] + [len(text)]
    return [part for start, end in zip([0] + starts, starts) if (part := text[start:end].strip())]


def body_options(blocks, *, labelled=True, image_choices=False):
    body, opts = [], {}
    active = None
    for block in blocks:
        if not isinstance(block, str) or not labelled:
            (opts[active] if active else body).append(render(block))
            continue
        matches = list(OPTION.finditer(block))
        if not matches:
            (opts[active] if active else body).append(rich(block))
            continue
        start = 0
        for m in matches:
            label = chr(ord('A') + 'ABCDEFGHＡＢＣＤＥＦＧＨ'.index(m[1]) % 8)
            # 顺序标签避免把 SQL、函数参数及字符串中的字母拆成选项。
            if label != chr(65 + len(opts)) and label not in opts:
                continue
            pre = block[start : m.start()].strip()
            if pre:
                (opts[active] if active else body).append(rich(pre))
            active = label
            opts.setdefault(label, [])
            start = m.end()
        tail = block[start:].strip()
        if tail:
            (opts[active] if active else body).append(rich(tail))
    stem = '<br>'.join(filter(None, body))
    if image_choices and not any(any(parts) for parts in opts.values()):
        # 原卷两道流程图题未印 A-D 标签，四幅连续选项图按版面先后排列。
        figs = list(re.finditer(r'<img [^>]+/>', stem))
        if len(figs) == 4 and not re.sub(r'<img [^>]+/>|<br>|\s', '', stem[figs[0].start() :]):
            opts = {chr(65 + i): [m[0]] for i, m in enumerate(figs)}
            stem = stem[: figs[0].start()].removesuffix('<br>')
    return stem, {k: '<br>'.join(v).replace('|', '&#124;') for k, v in opts.items()}


def option_string(options):
    return '|'.join(f'{letter}.{value}' for letter, value in options.items())


def parse_2023_answers(blocks):
    chapters = []
    for group in split_groups(blocks, lambda t: re.match(r'^第\d+章\s+', t)):
        title = re.sub(r'^第\d+章\s+', '', group[0])
        answers = {}
        tables = [b for b in group if isinstance(b, list)]
        if len(tables) != 1 or len(tables[0]) % 2:
            raise ValueError(f'{title}：答案表行数异常')
        rows = tables[0]
        for nums, vals in zip(rows[::2], rows[1::2]):
            for no, ans in zip(nums, vals, strict=True):
                if no.strip():
                    answers[int(no)] = _letters(ans)
        chapters.append((title, answers))
    return chapters


def choice_questions(blocks, *, chapters=None):
    if chapters is None:
        rounds = split_groups(blocks, lambda t: t.startswith('过关必刷'))
        sections = [
            (f'2025级选择题·{g[0].replace("（", "(").replace("）", ")")}', g, None) for g in rounds
        ]
    else:
        groups = split_groups(blocks, lambda t: '巩固练习' in t and '---' in t)
        sections = [
            (f'2023级选择题·{title}', g, ans)
            for g, (title, ans) in zip(groups, chapters, strict=True)
        ]
    for title, section, answers in sections:
        groups = split_groups(section, QNO.match)
        if answers is not None and set(answers) != set(range(1, len(groups) + 1)):
            raise ValueError(f'{title}：题数与连续编号的答案表不一致，停止导入')
        for position, group in enumerate(groups, 1):
            match = QNO.match(group[0])
            label = f'信息科技·{title}#{match[1]}'
            content = [group[0][match.end() :], *group[1:]]
            if answers is None:
                index = next(
                    i
                    for i, b in enumerate(content)
                    if isinstance(b, str) and b.startswith('本题答案')
                )
                answer, kind = parse_choice_answer(content[index])
                content = content[:index]
            else:
                answer = answers[position]
                kind = 'single'
                # 最后一题之后有下一章的装饰标题图（独立段落，在巩固练习之前）。
                if position == len(groups):
                    while content and isinstance(content[-1], str) and IMAGE.fullmatch(content[-1]):
                        content.pop()
            stem, opts = body_options(content, image_choices=True)
            if (
                not stem
                or list(opts) != list('ABCD')
                or not all(opts.values())
                or any(a not in opts for a in answer)
            ):
                raise ValueError(f'{label}：题干或选项不完整：{stem[:70]} / {opts}')
            yield dict(
                kind=kind,
                background=label,
                content=stem,
                options=option_string(opts),
                answer=answer,
                score=1,
            )


def choice_key(q):
    opts = {s[0]: normalize_dedup_key(s[2:]) for s in q['options'].split('|')}
    # 题图按内容哈希命名。选项改序但答案内容不变时，保留先读的 2025 版。
    # 若选项互相引用字母，不忽略顺序。
    ordered = any(re.search(r'[A-D](?:项|选项)|以上|上述', s) for s in opts.values())
    return (
        q['kind'],
        normalize_dedup_key(q['content']),
        tuple(opts.values()) if ordered else tuple(sorted(opts.values())),
        tuple(sorted(opts[k] for k in q['answer'])),
    )


def parse_sub_answer_line(raw):
    parts = [re.split(r'\$%\$', s.strip(' ，,\t')) for s in raw.split('&&&')]
    return '|'.join('//'.join(v.strip() for v in p) for p in parts), (
        [len(p) for p in parts] if len(parts) > 1 or len(parts[0]) > 1 else None
    )


def _parse_inline_answers(text):
    return {int(no): ans.strip() for no, ans in re.findall(r'[（(](\d+)[）)]\s*([^（(]+)', text)}


def comprehensive(blocks, key_blocks, summary):
    keys = {}
    for group in split_groups(key_blocks, QNO.match):
        answers = {}
        for lines in split_groups(group[1:], SUB.match):
            text = ' '.join(lines)
            m = SUB.match(text)
            ans = re.search(r'正确答案[：:]\s*(.+)$', text[m.end() :])
            if not ans:
                raise ValueError(f'{group[0]} {m[0]} 缺少答案')
            answers[int(m[1])] = (float(m[2]), KINDS[m[3].strip()], ans[1])
        keys[int(QNO.match(group[0])[1])] = answers
    for pos, group in enumerate(split_groups(blocks, QNO.match)):
        sample = pos == 0
        m = QNO.match(group[0])
        number = int(m[1])
        intro = [group[0][m.end() :]]
        subs = {}
        lines = intro
        for i, block in enumerate(group[1:], 1):
            if not isinstance(block, str):
                lines.append(block)
                continue
            if sample and '【参考答案】' in block:
                answer_lines = [block.partition('【参考答案】')[2]]
                for line in group[i + 1 :]:
                    if not isinstance(line, str) or not SAMPLE_SUB.match(line):
                        break
                    answer_lines.append(line)
                inline = _parse_inline_answers(' '.join(answer_lines))
                break
            for m in (SAMPLE_SUB if sample else SUB).finditer(block):
                prefix = block[: m.start()].strip()
                if prefix:
                    lines.append(prefix)
                lines = subs.setdefault(int(m[1]), [])
                block = block[m.end() :]
                break
            if block.strip():
                lines.append(block.strip())
        answers = (
            {
                n: (
                    3.0,
                    'judge'
                    if v in ('对', '错')
                    else ('single' if len(v) == 1 else 'multiple')
                    if re.fullmatch('[A-D]+', v)
                    else 'fill',
                    v,
                )
                for n, v in inline.items()
            }
            if sample
            else keys[number]
        )
        if list(subs) != list(answers):
            raise ValueError(f'综合第{number}题：小题编号 {list(subs)} 与答案 {list(answers)} 不符')
        items = []
        for n, lines in subs.items():
            score, kind, ans = answers[n]
            body, opts = body_options(
                lines, labelled=kind in ('single', 'multiple'), image_choices=True
            )
            if kind in ('single', 'multiple'):
                ans = _letters(ans)
                if any(c not in opts for c in ans):
                    raise ValueError(f'综合题{number}-{n}：{ans} 无对应选项：{body} / {opts}')
            elif kind == 'fill':
                ans, _ = parse_sub_answer_line(ans)
            if not body or not ans:
                raise ValueError(f'综合题{number}-{n}缺题干或答案')
            items.append(
                dict(
                    kind=kind,
                    no=n,
                    score=score,
                    content=body,
                    options=option_string(opts),
                    answer=ans,
                )
            )
        label = '样题' if sample else f'第{number}题'
        yield dict(
            kind='comprehensive',
            background=f'信息科技·2025级综合分析·{label}',
            content=label,
            background_html='<br>'.join(render(b) for b in intro if b),
            analysis=summary,
            subs=items,
            score=sum(s['score'] for s in items),
        )


def blank_scores_for(n):
    if n == 3:
        return [3, 3, 4]
    if not n:
        raise ValueError('程序题没有空位')
    scores = [round(10 / n, 2)] * n
    scores[-1] = round(10 - sum(scores[:-1]), 2)
    return scores


def allocate_scores(scores, total=20):
    """按原子题分值比例把综合题总分统一为 total（整数最大余数法）。"""
    old_total = sum(scores)
    if old_total <= 0:
        base = [total // len(scores)] * len(scores)
        base[-1] += total - sum(base)
        return base
    raw = [score * total / old_total for score in scores]
    base = [int(value) for value in raw]
    remaining = total - sum(base)
    order = sorted(
        range(len(scores)), key=lambda i: (raw[i] - base[i], i), reverse=True)
    for index in order[:remaining]:
        base[index] += 1
    return base


def python_code_to_html(code):
    ids = set()
    out = []
    for line in code.splitlines():

        def blank(m):
            key = str(1 + CIRCLES.index(m[0]))
            ids.add(key)
            return f'<span class="python-blank" id="blank_{key}">____</span>'

        # 注释中的「②处只需填一个数」不是额外一空；# 也可能在字符串中。
        pos = re.search(r'(?:^|\s)#', line)
        split = pos.start() if pos else len(line)
        out.append(BLANK.sub(blank, escape(line[:split])) + escape(line[split:]))
    return '<pre>' + '\n'.join(out) + '</pre>', sorted(ids, key=int)


def python_keys(blocks):
    result = defaultdict(list)
    for table in blocks:
        if not isinstance(table, list) or table[0][0].strip() != '文件夹':
            continue
        for row in table:
            if re.fullmatch(r'[0-9]+', row[0].strip()):
                result[int(row[0])].append(row[2:])
    return result


FOLDER = re.compile(r'(?:打开|打升)\s*[“"]?(?:[^\n”"。]*?[\\＼/])?(\d{1,3})(?=[”"\\＼/]|\s*文件夹)')
CODE_START = re.compile(
    r'^(?:#|import\s|from\s|def\s|for\s|while\s|if\s|print\s*\(|[\w, ]+\s*[=＝])'
)


def python_questions(blocks, key_blocks, source, target):
    keys = python_keys(key_blocks)
    seen = set()
    for group in split_groups(blocks, QNO.match):
        group[0] = QNO.sub('', group[0])
        text = '\n'.join(b for b in group if isinstance(b, str)).replace('\\\\', '\\')
        refs = {int(m[1]) for m in FOLDER.finditer(text) if int(m[1]) in keys}
        if len(refs) != 1:
            raise ValueError(f'程序题文件夹无法唯一确定：{refs} / {text[:240]}')
        folder = refs.pop()
        candidates = sorted((source / str(folder)).glob('*.py'))
        if len(candidates) == 1:
            file = candidates[0]
        else:
            mentioned = [p for p in candidates if p.name in text]
            file = next((p for p in mentioned if p not in seen), None)
            # 341 的修订版仍引用旧文件名，题目代码实际只有三个空。
            if file is None:
                nums = {c for c in BLANK.findall(text)}
                match = [
                    p
                    for p in candidates
                    if p not in seen and set(BLANK.findall(p.read_text('utf-8-sig'))) == nums
                ]
                if len(match) != 1:
                    raise ValueError(f'文件夹{folder}：无法匹配源文件 {mentioned}')
                file = match[0]
        if file in seen:
            raise ValueError(f'重复匹配程序文件 {file}')
        seen.add(file)
        code = file.read_text('utf-8-sig')
        code_html, ids = python_code_to_html(code)
        rows = keys[folder]
        n = len(ids)
        if len(rows) > 1:
            named = [r for r in rows if file.name in r[n:]]
            rows = named or [
                r
                for r in rows
                if not any('.py' in v for v in r[n:])
                and (len([v for v in r if v.strip() and v != '小改动']) == n)
            ]
        if (
            len(rows) != 1
            or ids != [str(i + 1) for i in range(n)]
            or any(not v.strip() for v in rows[0][:n])
            or len(rows[0]) < n
        ):
            raise ValueError(f'{file.name}：空位 {ids} 与参考答案行 {rows} 不匹配')
        ans = {
            k: '|'.join(re.sub(r'=\s+=', '==', v.strip()) for v in val.splitlines() if v.strip())
            for k, val in zip(ids, rows[0][:n], strict=True)
        }
        intro = []
        in_code = False
        for b in group:
            if not isinstance(b, str):
                intro.append(build_table_html(b))
                continue
            figures = IMAGE.findall(b)
            plain = IMAGE.sub('', b).strip()
            if CODE_START.match(plain) or BLANK.search(plain) and re.search(r'[:：#=]', plain):
                in_code = True
            if 'Python正考题' in plain or 'Python操作题' in plain:
                break
            if not in_code:
                # 原卷引用本机路径；学生使用下载按钮，不需要考机绝对路径。
                b = re.sub(r'[A-Za-z]:[\\＼][^\n”"，。]*?[\\＼](\d{1,3})(?=[”"\\＼])', r'\1', b)
                if b.strip():
                    intro.append(rich(b.strip()))
            else:
                intro.extend(rich(f'@@IMG:{f}@@') for f in figures)
        rel = f'python/{folder}/{file.name}'
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, dest)
        yield dict(
            kind='python_fill',
            background=f'信息科技·Python·文件夹{folder}#{file.name}',
            content='<br>'.join([*intro, code_html]),
            python_answers=ans,
            blank_scores=blank_scores_for(n),
            python_file=rel,
            file_name=file.name,
            score=10,
        )
    if seen != set(source.glob('*/*.py')):
        raise ValueError(f'未匹配的附件：{set(source.glob("*/*.py")) - seen}')


def build(source, out):
    images = out / 'images'
    images.mkdir(parents=True)

    def read(name):
        return read_blocks(source / name, images)

    q2025 = choice_questions(read('2025级 选择题过关必刷真题练习.docx'))
    for q in q2025:
        q['score'] = 2  # 2025 级选择题按 2 分一题（模拟卷 25 题共 50 分）
    q2023 = choice_questions(
        read('2023级 选择题真题练习.doc'),
        chapters=parse_2023_answers(read('2023级 选择题真题练习答案.doc')),
    )
    for q in q2023:
        q['score'] = 2  # 2023 级选择题同样按 2 分一题
    choices = [*q2025, *q2023]
    seen = {}
    duplicate = []
    conflicts = []
    for q in choices:
        key = choice_key(q)[:-1]
        if key in seen:
            preferred = seen[key]
            if choice_key(q)[-1] != choice_key(preferred)[-1]:
                conflicts.append(
                    f'答案冲突：{q["background"]}（{q["answer"]}） / '
                    f'{preferred["background"]}（采用 {preferred["answer"]}）'
                )
            duplicate.append((q['background'], preferred['background']))
        else:
            seen[key] = q
    summary = '<strong>综合分析题知识点汇总</strong>' + ''.join(
        build_table_html(b) for b in read('综合分析题知识点汇总.docx') if isinstance(b, list)
    )
    comprehensives = comprehensive(
        read('2025级综合分析正考题汇总.doc'), read('2025级综合分析题答案.doc'), summary
    )
    for comp in comprehensives:
        # 综合题总分统一 20 分（含样题），按原子题分值比例分配。
        # 样题按业务指定分值：1/2/3 题各 2 分，第 4 题 3 空共 9 分，
        # 第 5 题 3 分，第 6 题 2 分（合计 20）；其余题仍按比例分配。
        if (comp['background'].endswith('·样题')
                and len(comp['subs']) == 6):
            scores = [2, 2, 2, 9, 3, 2]
        else:
            scores = allocate_scores([sub['score'] for sub in comp['subs']], 20)
        for sub, score in zip(comp['subs'], scores, strict=True):
            sub['score'] = score
        comp['score'] = 20
    # 真卷校对更正：第 68 题最后一小题（多选）答案应为 ACD。
    for comp in comprehensives:
        if comp['background'] == '信息科技·2025级综合分析·第68题':
            for sub in comp['subs']:
                if sub['no'] == 6:
                    sub['answer'] = 'ACD'
    questions = [
        *seen.values(),
        *comprehensives,
        *python_questions(
            read('python/2025Python.doc'),
            read('python/2025PythonAnswer.doc'),
            source / 'python',
            out,
        ),
    ]
    if len({q['background'] for q in questions}) != len(questions):
        raise ValueError('存在重复来源编号，未发布')
    raw = json.dumps(
        {'meta': {'version': 2, 'subject': '信息科技'}, 'questions': questions},
        ensure_ascii=False,
        indent=1,
    )
    refs = set(IMAGE.findall(raw))
    if not refs or not all((images / f).is_file() for f in refs):
        raise ValueError('题图缺失，未发布')
    for p in images.iterdir():  # 仅处理本次新建的暂存目录，不打包章节装饰及已去重的题目
        if p.name not in refs:
            p.unlink()
    (out / 'bank.json').write_text(raw, encoding='utf8')
    stats = dict(
        Counter(q['kind'] for q in questions),
        原始选择题=len(choices),
        去重=len(duplicate),
        综合小题=sum(len(q.get('subs', [])) for q in questions),
        图片=len(refs),
        总题数=len(questions),
    )
    (out / 'build_report.txt').write_text(
        '\n'.join(
            [
                json.dumps(stats, ensure_ascii=False),
                *conflicts,
                *(f'{src} → {dst}' for src, dst in duplicate),
            ]
        ),
        encoding='utf8',
    )
    print(json.dumps(stats, ensure_ascii=False))


def main():
    # 全部校验通过才替换本工具生成的产物，解析出错不破坏上一次可用的题库。
    with tempfile.TemporaryDirectory(dir=OUT_DIR.parent, prefix='.tiku-build-') as tmp:
        ready = Path(tmp) / 'ready'
        old = Path(tmp) / 'previous'
        build(TIKU_DIR, ready)
        if OUT_DIR.exists():
            if not (OUT_DIR / 'bank.json').is_file():
                raise ValueError(f'输出目录不是已有题库：{OUT_DIR}')
            os.replace(OUT_DIR, old)
        try:
            os.replace(ready, OUT_DIR)
        except OSError:
            if old.is_dir():
                os.replace(old, OUT_DIR)
            raise


if __name__ == '__main__':
    main()
