# -*- coding: utf-8 -*-
"""课堂图板 AI 点评提示词构造（自 app.blueprints.ai 拆分）。"""


_DIAGRAM_SHAPE_LABELS = {
    'startend': '开始/结束', 'process': '处理', 'decision': '判断',
    'io': '输入/输出', 'text': '文字标签', 'prepare': '准备',
    'doc': '文档', 'cloud': '云/互联网', 'dot': '连接点',
    'router': '路由器/交换机', 'server': '服务器', 'pc': '计算机',
    'printer': '打印机', 'wifi': '无线信号', 'fw': '防火墙',
    'dmz': 'DMZ', 'wlc': '无线控制器', 'zone': '分区/标注',
}
_DIAGRAM_MAX_NODES = 300
_DIAGRAM_MAX_EDGES = 600
_DIAGRAM_MAX_ISSUES = 30
_DIAGRAM_MAX_PROMPT = 12000


def _diagram_short(value, limit):
    """只接受字符串字段，避免把任意嵌套对象 str() 成超长提示词。"""
    if not isinstance(value, str):
        return ''
    return value.strip()[:limit]


def _build_diagram_eval_prompt(payload, audience='中学生'):
    """把图板提交的结构化数据整理成受控提示词。

    只接受节点 / 连线 / 离线规则结论；客户端不能传 system prompt，
    避免这个端点变成绕过「学生 AI 仅限当前页面内容」的通用聊天代理。
    audience：按学生年级校准语言难度（未提供年级时为“中学生”）。
    """
    mode = payload.get('mode') if isinstance(payload, dict) else ''
    mode = mode if mode in ('flow', 'topo') else 'flow'
    kind = '网络拓扑图' if mode == 'topo' else '流程图'

    raw_nodes = payload.get('nodes') if isinstance(payload, dict) else None
    raw_edges = payload.get('edges') if isinstance(payload, dict) else None
    raw_issues = payload.get('issues') if isinstance(payload, dict) else None
    nodes = raw_nodes[: _DIAGRAM_MAX_NODES] if isinstance(raw_nodes, list) else []
    edges = raw_edges[: _DIAGRAM_MAX_EDGES] if isinstance(raw_edges, list) else []
    issues = raw_issues[: _DIAGRAM_MAX_ISSUES] if isinstance(raw_issues, list) else []

    name_by_id = {}
    node_lines = []
    for item in nodes:
        if not isinstance(item, dict):
            continue
        nid = _diagram_short(item.get('id'), 64)
        shape = _diagram_short(item.get('shape'), 40)
        text = _diagram_short(item.get('text'), 200) or '（空）'
        label = _DIAGRAM_SHAPE_LABELS.get(shape, shape or '图形')
        if nid:
            name_by_id[nid] = text
        node_lines.append(f'{len(node_lines) + 1}. [{label}] {text}')
    if not node_lines:
        return ''

    edge_lines = []
    for item in edges:
        if not isinstance(item, dict):
            continue
        frm = name_by_id.get(_diagram_short(item.get('from'), 64))
        to = name_by_id.get(_diagram_short(item.get('to'), 64))
        if not frm or not to:
            continue
        label = _diagram_short(item.get('label'), 60)
        edge_lines.append(f'「{frm}」→「{to}」' + (f'（{label}）' if label else ''))

    try:
        score = max(0, min(100, int(payload.get('score') or 0)))
    except (TypeError, ValueError):
        score = 0
    issue_lines = []
    for item in issues:
        text = _diagram_short(item, 200)
        if text:
            issue_lines.append('- ' + text)

    parts = [
        f'这是我画的{kind}。',
        f'图形（共 {len(node_lines)} 个）：',
        '\n'.join(node_lines),
        '',
        '连线（共 {} 条）：'.format(len(edge_lines)),
        '\n'.join(edge_lines) if edge_lines else '（还没有连线）',
        '',
        f'离线规则引擎给了 {score} 分。问题清单：',
        '\n'.join(issue_lines) if issue_lines else '（没有明显问题）',
        '',
        f'请用{audience}能听懂的话，说 3 条最值得改的地方。每条不超过 40 字，直接给建议，不要客套。',
    ]
    prompt = '\n'.join(parts)
    if len(prompt) > _DIAGRAM_MAX_PROMPT:
        prompt = prompt[:_DIAGRAM_MAX_PROMPT] + '\n…（内容过长，已截断）'
    return prompt
