# -*- coding: utf-8 -*-
"""内置 SheetJS 升级回归（2026-12-16）。

0.18.5 受 CVE-2023-30533（原型污染）与 CVE-2024-22363（ReDoS）影响；
已升级为官方 0.20.3（cdn.sheetjs.com 分发），并同步回退源与 SRI 哈希。
"""
import base64
import hashlib
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_bundled_sheetjs_is_upgraded_version():
    js = (ROOT / 'static' / 'xlsx' / 'xlsx.full.min.js').read_text(
        encoding='utf-8', errors='replace')
    assert 'e.version="0.20.3"' in js or 'e.version="0.20.' in js
    assert 'e.version="0.18.5"' not in js


def test_resource_loader_xlsx_mirror_and_sri_match_local_file():
    loader = (ROOT / 'static' / 'js' / 'resource-loader.js').read_text(
        encoding='utf-8')
    assert 'xlsx/0.18.5' not in loader and 'xlsx@0.18.5' not in loader
    assert 'cdn.sheetjs.com/xlsx-0.20.3/package/dist/xlsx.full.min.js' in loader
    data = (ROOT / 'static' / 'xlsx' / 'xlsx.full.min.js').read_bytes()
    digest = 'sha384-' + base64.b64encode(hashlib.sha384(data).digest()).decode()
    m = re.search(r"xlsx:\s*'(sha384-[^']+)'", loader)
    assert m, 'SRI_BY_TYPE 缺少 xlsx 哈希'
    assert m.group(1) == digest, 'xlsx SRI 哈希与本地 0.20.3 文件不一致'


def test_precompressed_gz_matches_new_sheetjs():
    import gzip
    gz = ROOT / 'static' / 'xlsx' / 'xlsx.full.min.js.gz'
    src = ROOT / 'static' / 'xlsx' / 'xlsx.full.min.js'
    assert gz.exists()
    assert gzip.decompress(gz.read_bytes()) == src.read_bytes()
