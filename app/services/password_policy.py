# -*- coding: utf-8 -*-
"""可选密码强度策略与教师/管理员首次登录强制改密（默认关闭）。

开关存于 SystemConfig，由管理端「系统开关」页维护：
- password_policy_enabled：开启后设置/修改密码需 ≥8 位、包含大写/小写/
  数字/特殊字符中至少三类，且拒绝常见弱口令与用户名/学号同值。
- force_password_change_enabled：开启后新创建或被重置密码的教师/管理员
  账号（has_changed_password=False）首次登录必须先修改密码。
"""
import secrets
import re
import string

from app.models import SystemConfig

PASSWORD_POLICY_KEY = 'password_policy_enabled'
FORCE_PASSWORD_CHANGE_KEY = 'force_password_change_enabled'

WEAK_PASSWORDS = {
    '123456', '1234567', '12345678', '123456789', '1234567890',
    '111111', '000000', '888888', '666666', '123123', 'abc123',
    'password', 'password1', 'password123', 'p@ssw0rd', 'passw0rd',
    'admin', 'admin123', 'admin888', 'admin@123', 'qwerty', 'qwerty123',
    'iloveyou', 'a123456', '1q2w3e4r', '1qaz2wsx', 'letmein', 'welcome',
}


def password_policy_enabled():
    try:
        return SystemConfig.get_bool(PASSWORD_POLICY_KEY, False)
    except Exception:
        return False


def force_password_change_enabled():
    try:
        return SystemConfig.get_bool(FORCE_PASSWORD_CHANGE_KEY, False)
    except Exception:
        return False


def validate_password(password, username='', student_number=''):
    """校验密码，返回 (ok, message)。

    基础约束始终生效（非空、6–50 位）；开启密码强度策略后追加复杂度要求。
    """
    pwd = '' if password is None else str(password)
    if not pwd.strip():
        return False, '密码不能为空'
    if len(pwd) < 6:
        return False, '密码长度至少6位'
    if len(pwd) > 50:
        return False, '密码长度不能超过50位'
    if not password_policy_enabled():
        return True, ''
    if len(pwd) < 8:
        return False, '密码至少 8 位（已启用密码强度策略）'
    if pwd.lower() in WEAK_PASSWORDS:
        return False, '密码过于简单，请更换更复杂的密码'
    if username and pwd.lower() == str(username).strip().lower():
        return False, '密码不能与用户名相同'
    if student_number and pwd == str(student_number).strip():
        return False, '密码不能与学号相同'
    kinds = sum((
        bool(re.search(r'[a-z]', pwd)),
        bool(re.search(r'[A-Z]', pwd)),
        bool(re.search(r'\d', pwd)),
        bool(re.search(r'[^A-Za-z0-9]', pwd)),
    ))
    if kinds < 3:
        return False, '密码需包含大写字母、小写字母、数字、特殊字符中的至少三类'
    return True, ''


def generate_temp_password(length=12):
    """生成满足当前密码策略的随机临时密码（用于新建学生/导入自动生成）。"""
    if not password_policy_enabled():
        from app.utils import generate_numeric_password
        return generate_numeric_password()
    length = max(8, int(length))
    alphabet = string.ascii_letters + string.digits + '@#%+=_-'
    while True:
        pwd = ''.join(secrets.choice(alphabet) for _ in range(length))
        if (any(c.islower() for c in pwd) and any(c.isupper() for c in pwd)
                and any(c.isdigit() for c in pwd)
                and any(c in '@#%+=_-' for c in pwd)
                and pwd.lower() not in WEAK_PASSWORDS):
            return pwd
