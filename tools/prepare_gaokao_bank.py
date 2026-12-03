# -*- coding: utf-8 -*-
"""内置高考数学题库素材准备：从 gaokaomath-main 复制到项目内。

素材体积较大且不入 git（见 .gitignore），仅在打安装包/本地联调前执行一次：

    python -X utf8 tools/prepare_gaokao_bank.py [gaokaomath-main 路径]

复制内容与用途（两个目录分工不同，均需保留）：
- data/gaokao.db.gz          → builtin-gaokao/gaokao.db.gz（安装时导入源；
                                需先按 pipeline.curate_figures --only-missing
                                用校对库 TikZ 源补齐题图）
- site/papers/*.html         → builtin-gaokao/site/papers/（导入权威成品页）
- data/assets/png、svg       → static/builtin-gaokao/assets/（运行时图形；
                                site 成品未内嵌 SVG 时由题目 HTML 引用，
                                含 TikZ 补图渲染出的 svg/curated）
- site/assets/katex/*        → static/katex/（KaTeX 本地渲染包）
"""
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main():
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / 'gaokaomath-main'
    required = [
        src / 'data' / 'gaokao.db.gz',
        src / 'site' / 'papers',
        src / 'data' / 'assets' / 'png',
        src / 'data' / 'assets' / 'svg',
        src / 'site' / 'assets' / 'katex' / 'katex.min.css',
        src / 'site' / 'assets' / 'katex' / 'katex.min.js',
        src / 'site' / 'assets' / 'katex' / 'contrib' / 'auto-render.min.js',
    ]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        print('缺少素材，请确认 gaokaomath-main 目录完整：')
        for item in missing:
            print('  -', item)
        sys.exit(1)

    (ROOT / 'builtin-gaokao').mkdir(exist_ok=True)
    shutil.copy2(src / 'data' / 'gaokao.db.gz',
                 ROOT / 'builtin-gaokao' / 'gaokao.db.gz')
    # site 成品试卷页：题干/选项/答案/解析/内嵌图形的权威来源
    site_papers = ROOT / 'builtin-gaokao' / 'site' / 'papers'
    site_papers.mkdir(parents=True, exist_ok=True)
    for f in (src / 'site' / 'papers').glob('*.html'):
        shutil.copy2(f, site_papers / f.name)

    assets = ROOT / 'static' / 'builtin-gaokao' / 'assets'
    assets.mkdir(parents=True, exist_ok=True)
    for name in ('png', 'svg'):
        target = assets / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src / 'data' / 'assets' / name, target)

    katex = ROOT / 'static' / 'katex'
    katex.mkdir(parents=True, exist_ok=True)
    shutil.copytree(src / 'site' / 'assets' / 'katex', katex, dirs_exist_ok=True)

    print('素材已就绪：')
    for path in (ROOT / 'builtin-gaokao' / 'gaokao.db.gz',
                 ROOT / 'builtin-gaokao' / 'site' / 'papers',
                 ROOT / 'static' / 'builtin-gaokao' / 'assets',
                 ROOT / 'static' / 'katex'):
        size = sum(f.stat().st_size for f in path.rglob('*')
                   if f.is_file()) if path.is_dir() else path.stat().st_size
        print(f'  {path.relative_to(ROOT)}  {size / 1024 / 1024:.1f} MB')


if __name__ == '__main__':
    main()
