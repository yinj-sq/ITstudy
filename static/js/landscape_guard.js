/* ITstudy 横屏守卫（可复用组件）— 版权所有 (C) 2025-2026 YINJUN
 *
 * 用途：为按横屏设计的页面（课堂大屏等）在手机上提供"强制横屏"体验。
 * 网页无法像原生 App 一样直接旋转屏幕，本组件采用行业通用做法：
 *   1. 触屏设备且处于竖屏时，弹出全屏遮罩提示旋转手机；
 *   2. 提供"尝试自动横屏"按钮：进入全屏后调用 Screen Orientation API
 *      （Android Chrome 支持；iOS Safari 不支持该 API，改为提示手动旋转）；
 *   3. 旋转到横屏后自动收起遮罩。
 *
 * 接入方式（页面模板中，放在 </body> 前或 head 内均可）：
 *   <script defer src="{{ versioned_static('js/landscape_guard.js') }}"></script>
 *
 * 可选配置（在引入本文件**之前**的内联脚本中定义）：
 *   window.ITSTUDY_LANDSCAPE_GUARD = {
 *     title: '请旋转手机至横屏观看',        // 遮罩主标题
 *     subtitle: '本页面按横屏设计',          // 副标题
 *     autoTry: true,                        // 是否显示"尝试自动横屏"按钮
 *   };
 */
(function () {
    'use strict';

    var cfg = window.ITSTUDY_LANDSCAPE_GUARD || {};
    var TITLE = cfg.title || '请旋转手机至横屏观看';
    var SUBTITLE = cfg.subtitle || '本页面按横屏设计，竖屏下无法正常展示';
    var AUTO_TRY = cfg.autoTry !== false;

    // ── 触屏检测：桌面投影仪/普通电脑不启用（旋转对它们无意义）──
    var IS_TOUCH = false;
    try {
        IS_TOUCH = (navigator.maxTouchPoints > 0) ||
            ('ontouchstart' in window) ||
            (window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
    } catch (e) { IS_TOUCH = false; }
    if (!IS_TOUCH) { return; }

    // ── 竖屏判定：matchMedia 为主，window.orientation 兜底旧 iOS ──
    // （window.orientation: 0/180=竖屏, ±90=横屏；已废弃但 iOS Safari 仍可用）
    function isPortrait() {
        try {
            if (window.matchMedia &&
                window.matchMedia('(orientation: portrait)').matches) {
                return true;
            }
        } catch (e) { /* 继续走兜底 */ }
        try {
            if (typeof window.orientation !== 'undefined') {
                return Math.abs(window.orientation) !== 90;
            }
        } catch (e) { /* ignore */ }
        return false;
    }

    // Screen Orientation API 可用性（iOS Safari 无 lock → 只能提示手动旋转）
    var CAN_LOCK = false;
    try {
        CAN_LOCK = !!(screen.orientation && screen.orientation.lock);
    } catch (e) { CAN_LOCK = false; }

    // ── 注入遮罩样式与 DOM ────────────────────────────────────
    var style = document.createElement('style');
    style.textContent = [
        '#itstudy-landscape-guard {',
        '  position: fixed; inset: 0; z-index: 2147483000;',
        '  display: flex; flex-direction: column; align-items: center;',
        '  justify-content: center; gap: 14px; padding: 24px;',
        '  background: #0a0a2e; color: #e0e0e0; text-align: center;',
        '  font-family: "Microsoft YaHei", "PingFang SC", sans-serif;',
        '  transition: opacity .25s ease;',
        '}',
        '#itstudy-landscape-guard.guard-hidden { opacity: 0;',
        '  pointer-events: none; }',
        '#itstudy-landscape-guard .guard-icon { animation: itstudy-guard-wobble 2.2s ease-in-out infinite; }',
        '#itstudy-landscape-guard .guard-title { font-size: 1.35rem;',
        '  font-weight: bold; margin: 0; }',
        '#itstudy-landscape-guard .guard-subtitle { font-size: .95rem;',
        '  color: #aab4c8; margin: 0; max-width: 26em; }',
        '#itstudy-landscape-guard .guard-btn { margin-top: 6px; padding: 10px 26px;',
        '  border: none; border-radius: 24px; font-size: 1rem; cursor: pointer;',
        '  background: linear-gradient(90deg, #ff6b35, #f7931e); color: #fff; }',
        '#itstudy-landscape-guard .guard-btn:disabled { opacity: .55; cursor: default; }',
        '#itstudy-landscape-guard .guard-hint { font-size: .85rem;',
        '  color: #8899bb; margin: 0; max-width: 26em; }',
        '@keyframes itstudy-guard-wobble {',
        '  0%, 100% { transform: rotate(0deg); }',
        '  50% { transform: rotate(90deg); }',
        '}'
    ].join('\n');
    document.head.appendChild(style);

    // 手机图标用内联 SVG（不依赖 fontawesome 加载顺序）
    var overlay = document.createElement('div');
    overlay.id = 'itstudy-landscape-guard';
    overlay.innerHTML =
        '<svg class="guard-icon" width="72" height="72" viewBox="0 0 24 24" fill="none" ' +
        'stroke="#00ff88" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" ' +
        'aria-hidden="true">' +
        '<rect x="7" y="2.5" width="10" height="19" rx="2.5"/>' +
        '<line x1="11" y1="18.5" x2="13" y2="18.5"/></svg>' +
        '<p class="guard-title"></p>' +
        '<p class="guard-subtitle"></p>' +
        '<p class="guard-hint" hidden></p>';
    overlay.querySelector('.guard-title').textContent = TITLE;
    overlay.querySelector('.guard-subtitle').textContent = SUBTITLE;

    var hint = overlay.querySelector('.guard-hint');
    if (!CAN_LOCK) {
        // iOS Safari：网页无法锁方向，给出系统级操作提示
        hint.hidden = false;
        hint.textContent = 'iPhone 请在控制中心关闭「竖排方向锁定」后手动旋转手机';
    } else if (AUTO_TRY) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'guard-btn';
        btn.textContent = '尝试自动横屏';
        btn.addEventListener('click', function () {
            btn.disabled = true;
            btn.textContent = '正在切换…';
            var docEl = document.documentElement;
            var fullscreen = docEl.requestFullscreen
                ? docEl.requestFullscreen()
                : Promise.reject(new Error('no fullscreen api'));
            fullscreen.then(function () {
                // 全屏成功后再锁方向（锁定失败时静默：用户手动旋转同样收起遮罩）
                try {
                    if (screen.orientation && screen.orientation.lock) {
                        var p = screen.orientation.lock('landscape');
                        if (p && p.catch) { p.catch(function () { /* ignore */ }); }
                    }
                } catch (e) { /* ignore */ }
                btn.textContent = '尝试自动横屏';
                btn.disabled = false;
            }).catch(function () {
                // 全屏被拒绝（无用户手势/浏览器限制）：回退提示手动旋转
                btn.textContent = '请手动旋转手机';
            });
        });
        overlay.appendChild(btn);
    }
    document.body.appendChild(overlay);

    // ── 状态同步：竖屏显示遮罩，横屏收起 ────────────────────────
    function sync() {
        var portrait = isPortrait();
        if (portrait) {
            overlay.classList.remove('guard-hidden');
        } else {
            overlay.classList.add('guard-hidden');
        }
    }
    // 初始状态；脚本 defer 执行时 body 已解析完毕，兜底挂 DOMContentLoaded
    if (document.body) { sync(); } else {
        document.addEventListener('DOMContentLoaded', sync);
    }
    window.addEventListener('orientationchange', sync);
    window.addEventListener('resize', sync);
    // 部分安卓浏览器旋转后 matchMedia 更新滞后，补一次延迟同步
    window.addEventListener('orientationchange', function () {
        setTimeout(sync, 300);
    });
})();
