# -*- coding: utf-8 -*-
"""安装器安全与数据保留加固回归（2026-12-16）。

- postgresql.txt / instance / logs ACL 收紧为仅 SYSTEM + Administrators；
- 安装时放行 TCP 5000 防火墙规则（private,domain），卸载时删除同名规则；
- 卸载「保留数据」分支同时保留根目录 admin_account*.txt 与 postgresql.txt
  （先备份进 instance，清理根目录后恢复），弹窗如实说明 Introduction 会清理。
"""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
NSI = ROOT / 'pack' / 'installer.nsi'


def _src():
    return NSI.read_text(encoding='utf-8')


def test_sensitive_files_acl_tightened():
    src = _src()
    assert 'icacls "$INSTDIR\\postgresql.txt" /inheritance:r /grant:r SYSTEM:F Administrators:F' in src
    assert 'icacls "$INSTDIR\\instance" /inheritance:r /grant:r SYSTEM:(OI)(CI)F Administrators:(OI)(CI)F' in src
    assert 'icacls "$INSTDIR\\logs" /inheritance:r /grant:r SYSTEM:(OI)(CI)F Administrators:(OI)(CI)F' in src


def test_firewall_rule_added_on_install_and_removed_on_uninstall():
    src = _src()
    add_rule = ('netsh advfirewall firewall add rule name="ITstudy HTTP 5000" '
                'dir=in action=allow protocol=TCP localport=5000 profile=private,domain')
    assert add_rule in src
    # 删除规则必须经 nsExec 执行：ExecWait 不经过 shell，带 >NUL 重定向会使
    # netsh 删规则静默失败（升级累积重复规则、卸载残留）。
    delete_cmd = (
        "nsExec::ExecToStack 'netsh advfirewall firewall delete rule "
        "name=\"ITstudy HTTP 5000\"'")
    assert delete_cmd in src
    assert src.count(delete_cmd) == 2
    assert "ExecWait 'netsh advfirewall firewall delete rule" not in src
    uninst = src[src.index('Section Uninstall'):]
    assert delete_cmd in uninst
    assert 'Introduction\\ 插件目录' in src


def test_keep_data_preserves_account_and_db_config_files():
    src = _src()
    keep = src[src.index('  keep_data:'):src.index('  del_prog:')]
    for name in ('admin_account.txt', 'admin_account.initial.txt', 'postgresql.txt'):
        assert f'CopyFiles /SILENT "$INSTDIR\\{name}" "$INSTDIR\\instance\\{name}"' in keep
    prog = src[src.index('  del_prog:'):src.index('    ; 内置资源是程序资产')]
    for name in ('admin_account.txt', 'admin_account.initial.txt', 'postgresql.txt'):
        assert f'CopyFiles /SILENT "$INSTDIR\\instance\\{name}" "$INSTDIR\\{name}"' in prog
    assert 'StrCpy $R8 "1"' in keep
    assert '保留根目录账号/数据库配置文件' in src
    # 保留数据分支不得删除 backups（含审计日志归档/备份）；回拷配置需重收紧 ACL
    assert 'RMDir /r "$INSTDIR\\backups"' not in keep
    assert 'icacls "$INSTDIR\\postgresql.txt" /inheritance:r /grant:r SYSTEM:F Administrators:F' in prog
    assert 'icacls "$INSTDIR\\admin_account.txt" /inheritance:r /grant:r SYSTEM:F Administrators:F' in prog
