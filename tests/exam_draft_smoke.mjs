/**
 * 在线考试 SSR 答卷草稿行为冒烟（Node VM 模拟浏览器环境）
 *
 * 从 templates/online_exam.html 抽取“答卷本地草稿”内联脚本，
 * 用最小 DOM/localStorage/window 桩验证：
 * 1) 进入页面能从 localStorage 恢复单选/多选/判断/填空/textarea 答案并显示提示；
 * 2) 作答变化 300ms 后写回 localStorage；
 * 3) 未交卷时 beforeunload 阻止直接离开；交卷成功（markSubmitted）清草稿并放行。
 */
import { readFileSync } from 'fs';
import { join } from 'path';
import vm from 'vm';

const root = process.cwd();
const tpl = readFileSync(join(root, 'templates/online_exam.html'), 'utf-8');
const marker = '// 答卷本地草稿';
const start = tpl.indexOf(marker);
if (start < 0) {
  console.error('FAIL: 模板中未找到答卷草稿脚本');
  process.exit(1);
}
const scriptStart = tpl.lastIndexOf('<script>', start) + '<script>'.length;
const scriptEnd = tpl.indexOf('</script>', start);
let src = tpl.slice(scriptStart, scriptEnd);
src = src.replace('{{ exam.id|tojson }}', '101')
         .replace('{{ (student.id if student else 0)|tojson }}', '7');

function makeEl(type, name, value) {
  return { type, name, value, checked: false };
}

const radios = [
  makeEl('radio', '101', 'A'), makeEl('radio', '101', 'B'),
  makeEl('radio', '103', 'true'), makeEl('radio', '103', 'false'),
  makeEl('radio', 'sub_9', 'A'), makeEl('radio', 'sub_9', 'B'),
];
const checkboxes = [
  makeEl('checkbox', '102', 'A'), makeEl('checkbox', '102', 'B'),
  makeEl('checkbox', '102', 'C'),
];
const texts = [makeEl('text', '104', '')];
const textareas = [makeEl('textarea', '105', '')];

const formHandlers = {};
const docHandlers = {};
const form = {
  addEventListener(type, fn) { formHandlers[type] = fn; },
  querySelectorAll(sel) {
    if (sel === 'input[type="radio"]:checked') return radios.filter((e) => e.checked);
    if (sel === 'input[type="checkbox"]:checked') return checkboxes.filter((e) => e.checked);
    if (sel === 'input[type="radio"]') return radios;
    if (sel === 'input[type="checkbox"]') return checkboxes;
    if (sel === 'input[type="text"], textarea') return texts.concat(textareas);
    return [];
  },
};
const notice = { removed: false, classList: { remove(c) { if (c === 'd-none') notice.removed = true; } } };
const timeEl = { textContent: '' };
const store = {};
const localStorage = {
  getItem(k) { return Object.prototype.hasOwnProperty.call(store, k) ? store[k] : null; },
  setItem(k, v) { store[k] = String(v); },
  removeItem(k) { delete store[k]; },
};
const windowHandlers = {};
const windowObj = {
  addEventListener(type, fn) { windowHandlers[type] = fn; },
  removeEventListener(type) { delete windowHandlers[type]; },
};
const context = {
  document: {
    hidden: false,
    addEventListener(type, fn) { docHandlers[type] = fn; },
    removeEventListener(type) { delete docHandlers[type]; },
    getElementById(id) {
      if (id === 'exam-form') return form;
      if (id === 'exam-draft-notice') return notice;
      if (id === 'exam-draft-time') return timeEl;
      return null;
    },
  },
  window: windowObj,
  localStorage,
  examEndLocked: false,
  setTimeout,
  clearTimeout,
  console,
  Date,
};
windowObj.window = windowObj;

const KEY = 'itstudy_exam_draft:101:7';
localStorage.setItem(KEY, JSON.stringify({
  answers: { '101': 'A', '102': 'A,C', '103': 'true', '104': 'hello', 'sub_9': 'B', '105': '简答内容' },
  savedAt: 1700000000000,
}));

vm.runInNewContext(src, context, { filename: 'online_exam_draft.js' });

const fail = (msg) => { console.error('FAIL: ' + msg); process.exit(1); };

// ① 恢复
if (!radios[0].checked || radios[1].checked) fail('单选题未恢复');
if (!radios[2].checked || radios[3].checked) fail('判断题未恢复');
if (!checkboxes[0].checked || checkboxes[1].checked || !checkboxes[2].checked) fail('多选题未恢复');
if (radios[4].checked || !radios[5].checked) fail('综合题子题未恢复');
if (texts[0].value !== 'hello') fail('填空题未恢复: ' + texts[0].value);
if (textareas[0].value !== '简答内容') fail('简答题未恢复');
if (!notice.removed) fail('草稿恢复提示未显示');
if (!timeEl.textContent) fail('恢复时间未显示');
console.log('PASS 1/4: 本地草稿正确恢复到各题型控件并显示提示');

// ② 变更后防抖保存
radios[1].checked = true; radios[0].checked = false;
checkboxes[0].checked = true; checkboxes[1].checked = true; checkboxes[2].checked = false;
texts[0].value = 'changed';
formHandlers.change();
await new Promise((r) => setTimeout(r, 450));
let saved = JSON.parse(localStorage.getItem(KEY) || '{}');
if (!saved.answers || saved.answers['101'] !== 'B') fail('单选题变更未保存: ' + JSON.stringify(saved));
if (saved.answers['102'] !== 'A,B') fail('多选题变更未保存: ' + JSON.stringify(saved));
if (saved.answers['104'] !== 'changed') fail('填空题变更未保存: ' + JSON.stringify(saved));
if (typeof saved.savedAt !== 'number') fail('savedAt 缺失');
console.log('PASS 2/4: 作答变化后写入 localStorage');

// ③ 未交卷离开提醒
if (typeof windowHandlers.beforeunload !== 'function') fail('未注册 beforeunload');
let prevented = false;
windowHandlers.beforeunload({ preventDefault() { prevented = true; } });
if (!prevented) fail('未交卷时 beforeunload 未阻止离开');
// 锁定（到点/收卷自动提交中）后不再打扰
context.examEndLocked = true;
prevented = false;
windowHandlers.beforeunload({ preventDefault() { prevented = true; } });
if (prevented) fail('examEndLocked 时仍触发 beforeunload');
context.examEndLocked = false;
console.log('PASS 3/4: 未交卷离开触发提醒，锁定后不打扰');

// ④ 考试行为监控：切屏计数与离开时长上报（须在交卷停止监控前验证）
context.document.hidden = true;
docHandlers.visibilitychange();
context.document.hidden = false;
docHandlers.visibilitychange();
const monitorSnap = windowObj.__examDraft.snapshot();
if (monitorSnap.switch_count !== 1) {
  fail('切屏次数统计异常: ' + JSON.stringify(monitorSnap));
}
if (typeof monitorSnap.away_seconds !== 'number' || monitorSnap.away_seconds < 0) {
  fail('离开时长统计异常: ' + JSON.stringify(monitorSnap));
}
console.log('PASS 4/5: 切屏次数与离开时长可上报（snapshot）');

// ⑤ 交卷成功清理草稿并解除提醒（同时停止行为监控）
if (!windowObj.__examDraft || typeof windowObj.__examDraft.markSubmitted !== 'function') {
  fail('未暴露 __examDraft.markSubmitted');
}
windowObj.__examDraft.markSubmitted();
if (localStorage.getItem(KEY) !== null) fail('交卷后草稿未清除');
prevented = false;
windowHandlers.beforeunload({ preventDefault() { prevented = true; } });
if (prevented) fail('交卷后 beforeunload 仍阻止离开');
const afterSubmit = windowObj.__examDraft.snapshot();
if (afterSubmit.switch_count !== monitorSnap.switch_count) {
  fail('交卷后仍继续累计切屏次数');
}
console.log('PASS 5/5: 交卷成功后清除草稿、放行离开并停止监控');
console.log('ALL EXAM DRAFT TESTS PASSED');
