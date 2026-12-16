# -*- coding: utf-8 -*-
"""通用知识点标签规则分类（信息科技题库等无高考知识点映射的题目）。

仅做轻量关键词归类，返回 1–2 个知识点标签（以顿号连接）；管理员/教师
可在题目编辑或导入表格中覆盖为更精确的标签。
"""
import re

_RULES = (
    ('Python 程序设计', (
        'python', '列表', '字典', '元组', '循环', '函数', '变量', '代码',
        '程序', 'print', 'range', 'append', '字符串')),
    ('算法与数据结构', (
        '算法', '排序', '查找', '栈', '队列', '链表', '树', '复杂度',
        '递归', '二分')),
    ('数据处理与电子表格', (
        'excel', '电子表格', '表格', '数据', '统计', '图表', '筛选', '排序表')),
    ('网络与互联网', (
        '网络', 'http', 'ip地址', '域名', '协议', '浏览器', '网页', 'web',
        'url', 'html', 'css', 'tcp', 'dns', '路由器')),
    ('信息安全', (
        '安全', '病毒', '加密', '密码', '隐私', '防火墙', '钓鱼', '木马',
        '泄露', '漏洞')),
    ('人工智能与大数据', (
        '人工智能', '机器学习', '神经网络', '模型', '大数据', '深度学习',
        'ai', '训练')),
    ('物联网与硬件', (
        '物联网', '传感器', '单片机', '硬件', '电路', '嵌入式', '芯片',
        '开发板', 'esp32')),
    ('多媒体与图像', (
        '图像', '音频', '视频', '多媒体', '像素', '分辨率', '图片', '色彩')),
    ('数据库', (
        '数据库', 'sql', '记录', '字段', '查询语句')),
    ('计算机基础与编码', (
        '二进制', '进制', '编码', 'ascii', 'unicode', '字符', '计算机',
        '存储', 'cpu', '内存', '操作系统', '字节', '文件')),
)


def classify_knowledge_point(text, max_tags=2):
    """根据题干/来源文本推断通用知识点标签；未命中返回空字符串。"""
    content = str(text or '').lower()
    if not content:
        return ''
    hits = []
    for label, keywords in _RULES:
        score = 0
        for kw in keywords:
            if kw.lower() in content:
                score += len(kw)
        if score:
            hits.append((score, label))
    if not hits:
        return ''
    hits.sort(key=lambda item: (-item[0], item[1]))
    tags = []
    for _score, label in hits:
        if label not in tags:
            tags.append(label)
        if len(tags) >= max(1, int(max_tags or 1)):
            break
    return '、'.join(tags)


def split_knowledge_points(text, max_tags=6):
    """把 'A、B, C/A' 形式的通用知识点标签拆成去重列表。"""
    if not text:
        return []
    parts = re.split(r'[、,，;/|]+', str(text))
    out = []
    for part in parts:
        name = part.strip()
        if name and name not in out:
            out.append(name)
        if len(out) >= max_tags:
            break
    return out
