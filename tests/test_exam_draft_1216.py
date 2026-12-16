# -*- coding: utf-8 -*-
"""答卷本地草稿与离开提醒回归（2026-12-16）。

- SSR 考试页：作答变化写 localStorage（键含 exam_id + student_id），
  再次进入恢复并显示提示，beforeunload 在未交卷时提醒，交卷成功清除草稿；
- SPA 考试页：同样的草稿保存/恢复/清除与 beforeunload 逻辑。
Node VM 行为测试见 tests/exam_draft_smoke.mjs。
"""
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def test_exam_draft_js_behavior_smoke():
    """Node 模拟验证 SSR 草稿恢复/保存/离开提醒/交卷清理行为。"""
    result = subprocess.run(
        ['node', 'tests/exam_draft_smoke.mjs'],
        cwd=str(_ROOT),
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        timeout=60,
    )
    print(result.stdout)
    assert result.returncode == 0, f'Node 草稿冒烟失败:\n{result.stderr}'
    assert 'ALL EXAM DRAFT TESTS PASSED' in result.stdout


def test_ssr_template_has_draft_contract():
    tpl = (_ROOT / 'templates' / 'online_exam.html').read_text(encoding='utf-8')
    assert 'exam-draft-notice' in tpl
    assert "itstudy_exam_draft:' + examId + ':' + studentId" in tpl
    assert 'localStorage.setItem(storageKey' in tpl
    assert "addEventListener('beforeunload'" in tpl
    assert 'window.__examDraft.markSubmitted()' in tpl
    # 键必须包含学生会话维度：同机换人不能互相恢复答案
    assert 'student.id if student else 0' in tpl


def test_spa_examtake_has_draft_contract():
    js = (_ROOT / 'frontend' / 'views' / 'ExamTake.js').read_text(encoding='utf-8')
    assert 'itstudy_exam_draft:' in js
    assert 'window._appAuth' in js
    assert 'draftRestored' in js
    assert 'discardDraft' in js
    assert 'localStorage.setItem(draftKey()' in js
    assert "addEventListener('beforeunload'" in js
    assert 'removeEventListener(\'beforeunload\'' in js
    # 交卷成功分支先清草稿再跳转结果页
    ok_idx = js.index('draftSubmitted = true')
    assert 'clearDraft()' in js[ok_idx:ok_idx + 120]
    # 保存/恢复/清理动作接到响应式状态
    assert 'Vue.watch(answers, scheduleSaveDraft' in js
    assert 'Vue.watch(subAnswers, scheduleSaveDraft' in js
    assert 'if (restoreDraft()) draftRestored.value = true' in js
