# -*- coding: utf-8 -*-
"""安装器 / 启动脚本 Python 探测回归（2026-12-16）。

用户环境 PATH 中 %LOCALAPPDATA%\\Microsoft\\WindowsApps\\python.exe 是微软商店
“应用执行别名”占位程序，裸 `python -m venv` 命中它返回 9009。修复后：
- 安装器与 run_zh.bat 遍历 where python 输出时跳过含 WindowsApps 的路径，
  逐个用 --version 验证，优先选择受支持版本（3.10–3.14），并回退 py -3；
- 之后统一使用解析出的绝对路径（$PY_EXE / !PYTHON_EXE!）创建 venv；
- run_zh.bat 在线安装补齐 -c constraints.txt 并校验 Python 版本区间。
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
NSI = ROOT / 'pack' / 'installer.nsi'
BAT = ROOT / 'run_zh.bat'


def test_installer_resolves_real_python_skipping_windowsapps_alias():
    src = NSI.read_text(encoding='utf-8')
    assert 'Function ResolvePython' in src
    assert 'findstr /V /I /C:WindowsApps' in src
    assert 'py -3 -c "import sys;print(sys.executable)"' in src
    # 环境检测页与安装段（含 /S 静默安装）都调用解析函数
    assert src.count('Call ResolvePython') >= 2
    # venv 创建与日志改用解析出的绝对路径
    assert '"$PY_EXE" -m venv "$INSTDIR\\venv"' in src
    assert 'Selected-Python: $PY_EXE' in src
    assert 'cmd.exe" /c "python --version' not in src
    assert 'cmd.exe" /c "python -m venv' not in src
    # PostgreSQL socket 探测同样使用解析出的解释器
    assert 'nsExec::ExecToStack "$\\"$PY_EXE$\\" -c $\\"import socket;' in src
    # 找不到可用解释器时在创建 venv 前明确中止
    assert '未找到可用 Python' in src


def test_run_zh_bat_skips_alias_checks_version_and_uses_constraints():
    src = BAT.read_text(encoding='utf-8')
    assert 'findstr /V /I /C:WindowsApps' in src
    assert 'py -3 -c "import sys;print(sys.executable)"' in src
    assert '"!PYTHON_EXE!" -m venv' in src
    assert 'PY_COMPAT' in src
    assert '-c "%~dp0constraints.txt"' in src
    assert src.count('-c "%~dp0constraints.txt"') == 3
    assert '\npython -m venv ' not in src
    assert '\npython --version' not in src


def test_run_zh_bat_is_ascii_only_to_avoid_cp936_garble():
    """run_zh.bat 必须纯 ASCII + CRLF：中文 Windows cmd 默认 CP936 会把
    UTF-8 中文注释错位解码，吞掉后续 for /f 命令（曾导致 '鍘?where' 报错）。"""
    raw = BAT.read_bytes()
    bad = [i + 1 for i, line in enumerate(raw.split(b'\r\n'))
           if any(b > 127 for b in line)]
    assert not bad, f'run_zh.bat 第 {bad} 行含非 ASCII 字符'
    assert raw.count(b'\n') == raw.count(b'\r\n'), 'run_zh.bat 必须使用 CRLF 行尾'
