# -*- coding: utf-8 -*-
"""内置资源注册表：停用墓碑与恢复入口共用。

内置资源随版本分发，管理员可改元数据、停用/恢复；`builtin_key` 用于种子
幂等与墓碑键。当前注册：化学仿真工作台、初识化学离线子站，以及目录 1/
中的三套信息科技 Python 资源，以及流程拓扑图画板 V4.0。
"""

BUILTIN_LABELS = {
    'chem_lab': '化学仿真',
    'chem_intro': '初识化学',
    'it_python_basic': 'Python 基础',
    'it_python_crawler': 'Python 进阶之爬虫',
    'it_python_ai': 'Python 进阶之大数据与人工智能',
    'it_flow_topology': '流程拓扑图画板 V4.0',
}


def suppressed_builtin_items():
    """已被管理员停用（墓碑）的内置资源列表（供管理端恢复入口）。"""
    from app.models import SystemConfig
    return [{'key': key, 'label': label}
            for key, label in BUILTIN_LABELS.items()
            if SystemConfig.get(f'builtin_suppressed:{key}') == '1']


def restore_builtin(key):
    """恢复被停用的内置资源（清除墓碑后重跑种子）。"""
    from app.extensions import db
    from app.models import SystemConfig
    if key not in BUILTIN_LABELS:
        return 0
    SystemConfig.set(f'builtin_suppressed:{key}', '0')
    db.session.commit()
    if key == 'chem_lab':
        from app.blueprints.chem_lab import ensure_chem_lab_resource
        return ensure_chem_lab_resource()
    if key == 'chem_intro':
        from app.blueprints.chem_intro import ensure_chem_intro_resource
        return ensure_chem_intro_resource()
    if key in ('it_python_basic', 'it_python_crawler', 'it_python_ai',
               'it_flow_topology'):
        from app.blueprints.builtin_it import ensure_builtin_it_resources
        return ensure_builtin_it_resources()
    return 0
