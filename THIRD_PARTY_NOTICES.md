# ITstudy 第三方组件与开源许可声明（THIRD_PARTY_NOTICES）

> 适用版本：ITstudy V6.3.0 及以上 ｜ 更新日期：2026-12-16

## 一、ITstudy 平台自身许可

ITstudy 智慧教学平台程序（Copyright (C) 2025-2026 YINJUN 及贡献者）依据
**GNU General Public License v3.0（GPL-3.0-only）** 发布。完整许可文本见项目根目录
[`LICENSE`](LICENSE)，站内访问路径为 `/license`。

在遵守 GPL v3.0 条款的前提下，你有权使用、学习、复制、修改和再分发本软件。
再分发时须保留版权与许可声明，并按 GPL v3.0 的要求向接收者提供对应源码或获取源码的途径。
本软件按“现状”提供，不附带任何明示或暗示的担保。

平台自身页面页脚与内置课程页面均标注开源许可信息；初识系列插件为单独分发的独立插件，
插件页面不额外标注本平台 GPL 声明，其内部许可与引用以插件自带说明为准。

## 二、随平台分发的第三方组件

详细的组件清单、版本与许可信息见 [`docs/第三方组件与许可说明.md`](docs/第三方组件与许可说明.md)，
站内访问路径为 `/third-party`。要点如下：

| 组件 | 许可 | 合规提示 |
|------|------|----------|
| Flask / Werkzeug / Jinja2 等 Python 依赖 | BSD / MIT / LGPL / Apache-2.0 / PSF 等 | 保留各组件许可与版权声明（见安装目录 wheel 包内许可文件） |
| Bootstrap 5.3、Vue 3、Chart.js、KaTeX、marked、highlight.js 等 | MIT / BSD-3-Clause / Apache-2.0 | 保留版权与许可声明 |
| Font Awesome Free | 图标 CC BY 4.0 / 字体 SIL OFL 1.1 / 代码 MIT | 保留署名与许可 |
| SheetJS (xlsx) 0.20.3 | Apache-2.0 | 保留 NOTICE/LICENSE |
| PPTist | AGPL-3.0（上游） | 与 GPL-3.0 平台组合分发或对外提供服务时，涉及 PPTist 的部分仍须履行 AGPL-3.0 义务（提供对应源码、保留声明）；如无法满足请替换该组件 |
| GeoGebra 离线包 | GeoGebra 非商业许可 | 仅限非商业教学使用；商业用途须另行取得授权或移除 |
| Ketcher / OpenChemLib / 3Dmol / Mol* / Three.js | Apache-2.0 / BSD / MIT | 保留各自许可声明 |
| 内置题库与模拟卷等内容 | 公开教学资料整理 | 仅供学校内部教学与学习研究；如权利人提出异议将及时核实处理 |
| 初识物理 / 化学 / 生物 / 地理插件 | 单独分发 | 不额外标注本平台 GPL 声明；其内部第三方素材与引用以各插件自带说明为准 |

## 三、分发与合规说明

1. 对外分发安装包或部署服务时，请随附本文件、`LICENSE` 与 `docs/第三方组件与许可说明.md`，
   并保留安装目录随附的第三方许可文件。
2. 如修改了 PPTist 等 AGPL-3.0 组件或以网络服务方式向其用户提供修改后的版本，
   须按 AGPL-3.0 向对应用户提供修改后的源码。
3. 本文件不构成法律意见；正式对外发布或商业使用时，请逐项核对实际交付包中的许可文件。

联系方式：188878477@qq.com
