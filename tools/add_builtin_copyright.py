# -*- coding: utf-8 -*-
"""为内置资源页面注入版权归属声明（YINJUN）。

覆盖：
- 目录 ``1/`` 下三套 Python 课程（源目录，随安装包分发）
- ``static/uploads/`` 下三套 Python 课程（当前运行副本）
- ``Introduction-Chemistry/`` 初识化学全部 HTML（随安装包分发）

服务端还会在 Flask 下发初识化学页面时补一次（见 app/blueprints/chem_intro.py）；
两处共用 ``ITSTUDY_COPYRIGHT`` 标记，重复执行或重复注入均不会叠加。

用法（项目根目录）：
    python tools/add_builtin_copyright.py            # 写入
    python tools/add_builtin_copyright.py --check    # 只检查，缺失时退出码 1
"""
import argparse
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKER = 'ITSTUDY_COPYRIGHT'

COPYRIGHT_TEXT = (
    '© 2025-2026 YINJUN 版权所有 · 允许教学与个人学习使用 · '
    '商业用途请联系权利人 YINJUN（188878477@qq.com）获得授权'
)

FLOW_STYLE = (
    'margin:24px auto 16px;max-width:960px;padding:10px 16px;'
    'border-top:1px solid rgba(148,163,184,.35);text-align:center;'
    "font:12px/1.6 -apple-system,BlinkMacSystemFont,'Segoe UI',"
    "'Microsoft YaHei',sans-serif;color:#64748b;"
)
FIXED_STYLE = (
    'position:fixed;left:50%;bottom:6px;transform:translateX(-50%);'
    'z-index:2147483000;pointer-events:none;white-space:nowrap;'
    'padding:3px 12px;border-radius:999px;background:rgba(15,23,42,.78);'
    "color:#e5e7eb;font:11px/1.5 -apple-system,BlinkMacSystemFont,'Segoe UI',"
    "'Microsoft YaHei',sans-serif;box-shadow:0 2px 8px rgba(15,23,42,.25);"
)


def _block(fixed=False):
    style = FIXED_STYLE if fixed else FLOW_STYLE
    return (
        f'<!-- {MARKER}:begin -->\n'
        f'<div id="itstudy-copyright" style="{style}">{COPYRIGHT_TEXT}</div>\n'
        f'<!-- {MARKER}:end -->'
    )


def _targets():
    dirs = [ROOT / '1' / name for name in (
        'python基础', 'Python进阶之爬虫', 'Python进阶之大数据与人工智能')]
    dirs += [ROOT / 'static' / 'uploads' / name for name in (
        'python基础', 'Python进阶之爬虫', 'Python进阶之大数据与人工智能')]
    dirs.append(ROOT / 'Introduction-Chemistry')
    return [d for d in dirs if d.is_dir()]


def _iter_html(root):
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in ('__pycache__', 'venv', '.git')]
        for fn in sorted(files):
            if not fn.lower().endswith(('.html', '.htm')) or fn.endswith('.bak'):
                continue
            yield Path(folder) / fn


def _is_fixed(path):
    return path.name.lower() == 'index-offline.html'


_BLOCK_RE = re.compile(
    r'<!--\s*ITSTUDY_COPYRIGHT:begin\s*-->.*?'
    r'<!--\s*ITSTUDY_COPYRIGHT:end\s*-->',
    re.IGNORECASE | re.DOTALL)


def _inject(text, fixed):
    block = _block(fixed)
    if MARKER in text:
        # 已注入过：用当前文案整块替换（联系方式等更新可随之生效）
        return _BLOCK_RE.sub(lambda _m: block, text, count=1)
    idx = text.lower().rfind('</body>')
    if idx < 0:
        return text.rstrip() + '\n' + block + '\n'
    return text[:idx] + block + '\n' + text[idx:]


def main():
    parser = argparse.ArgumentParser(description='为内置资源页面注入 YINJUN 版权声明')
    parser.add_argument('--check', action='store_true', help='只检查，不写入')
    args = parser.parse_args()
    outdated = []
    updated = 0
    for root in _targets():
        for path in _iter_html(root):
            try:
                text = path.read_text(encoding='utf-8')
            except UnicodeDecodeError:
                text = path.read_text(encoding='utf-8', errors='ignore')
            if MARKER in text and COPYRIGHT_TEXT in text:
                continue
            outdated.append(path)
            if not args.check:
                new_text = _inject(text, _is_fixed(path))
                if new_text != text:
                    path.write_text(new_text, encoding='utf-8')
                    updated += 1
    if args.check:
        if outdated:
            print(f'版权声明缺失或文案过期: {len(outdated)} 个页面')
            for p in outdated[:10]:
                print('  ', p.relative_to(ROOT))
            return 1
        print('版权声明检查通过（全部页面已包含当前文案）')
        return 0
    print(f'已更新 {updated} 个页面的版权声明')
    return 0


if __name__ == '__main__':
    sys.exit(main())
