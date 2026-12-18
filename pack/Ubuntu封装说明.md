# ITstudy Ubuntu 封装说明（.run 自解压安装包）

适用版本：ITstudy v6.3.1+ ｜ 与 [封装说明.md](封装说明.md)（Windows 通道）并列的
Linux 交付通道说明。

> **本文档解决什么问题**：把 ITstudy 打包成 Ubuntu 自解压安装包
> （`ITstudy-v6.3.1-Setup-Ubuntu-x64.run`），`sudo bash xxx.run` 即可交互安装。
>
> **谁需要读**：负责发布 Ubuntu 安装包的人（构建流程 + 构建前检查）、
> 测试安装包的人（安装后验证）。

## 一、产物与目录

| 文件 | 说明 |
|------|------|
| `build-installer-ubuntu.ps1` | 一键构建脚本（Windows 构建机，PowerShell 5.1+） |
| `installer-ubuntu.sh` | 交互安装向导（随包执行，安装/升级/卸载） |
| `run-header.sh` | 自解压头脚本（**纯 ASCII**，与 tar 载荷字节拼接） |
| `wheels-linux/` | Linux 离线 wheel（cp311 + manylinux，按 constraints.txt 钉版本） |
| `ITstudy-vX.Y.Z-Setup-Ubuntu-x64.run` | 构建产物（头脚本 + tar.gz 载荷） |
| `ITstudy-vX.Y.Z-Setup-Ubuntu-x64.run.sha256` | 校验和（裸哈希值，与 Windows 包同格式） |
| `build-ubuntu.log` | 本次构建日志 |

目标机部署形态：systemd + Waitress（非 root 用户 `itstudy`），见
[docs/Ubuntu裸机部署.md](../docs/Ubuntu裸机部署.md)。

## 二、构建环境（构建机器）

与 Windows 通道共用一台 Windows 构建机：

| 项 | 是否必需 | 说明 |
|----|----------|------|
| PowerShell 5.1+ | ✅ | 构建脚本运行环境 |
| Python 3.x（任意小版本） | ✅ | 跑种子生成/预压缩工具 + 下载 wheels（wheel 的 cp 标记由 `--python-version 311` 显式指定，与构建机 Python 无关） |
| **Git for Windows** | ✅ | 必须用其自带 GNU tar 打包（见下方编码陷阱） |
| robocopy.exe | ✅ | Windows 自带 |
| 联网 | ✅ | 下载 Linux wheels（`-SkipWheelDownload` 可跳过） |
| bash（冒烟测试） | ⚠️ 可选 | Git 自带；`-SelfTest` 时用 |

## 三、构建命令

在**项目根目录**执行：

```powershell
& .\pack\build-installer-ubuntu.ps1            # 完整构建
& .\pack\build-installer-ubuntu.ps1 -SkipWheelDownload   # 复用已有 wheels-linux
& .\pack\build-installer-ubuntu.ps1 -SelfTest  # 构建后在本机 bash 冒烟验证
```

**成功标志**：`pack\` 下出现 `ITstudy-v6.3.1-Setup-Ubuntu-x64.run`（约 400 MB）
与同名 `.sha256`，且 `-SelfTest` 输出 `冒烟测试通过: ... ITstudy v6.3.1`。

构建脚本依次执行：版本单源读取（`app/config.py` 的 `APP_VERSION`）→ 模拟卷种子
生成（`tools/create_it_mock_exams.py`）→ 预压缩副本校准（`tools/precompress_static.py`）
→ Linux wheels 下载 → payload 组装 → tar 打包 → 拼接自解压头 → SHA256 → 冒烟测试。

## 四、Linux wheels 下载（平台覆盖是混的，勿用单平台整批下载）

从 `constraints.txt` 过滤掉 `pywin32` 后逐包下载：

```
pip download <包==版本> --no-deps --only-binary=:all: \
    --platform manylinux_2_28_x86_64 --implementation cp \
    --abi cp311 --python-version 311 -d pack\wheels-linux
```

- **2_28 优先、2_17 回退**：实测依赖平台覆盖不一——`greenlet 3.5+` 只发布
  2_28 wheel（要求 glibc ≥ 2.28，即 Ubuntu 20.04+），`brotli` 只发布
  2014/2_17。2_17 wheel 在 glibc 更高的系统上同样可运行，混装无兼容问题
  （本项目支持 Ubuntu 22.04/24.04，glibc ≥ 2.35）
- `--no-deps`：constraints.txt 是完整依赖闭包（同 Windows 通道约定），
  逐项下载不依赖构建机平台解析
- abi3 wheel（cryptography 等）在显式 `--abi cp311` 下正常接受，实测通过
- 个别包下载失败会在构建日志列出，安装包缺失时目标机回退在线镜像；
  **断网机房发布前必须确认日志无缺失项**

## 五、payload 打包边界（与 Windows 通道同口径）

随包分发（✅）与排除（❌）：

```text
app/ templates/ migrations/ frontend/ docs/ tools/ deploy/   ✅
static/（uploads/homework/submissions/chunks/question_img
        内容排除、目录预建为空）                             ✅/❌
entrypoint.py app.py LICENSE README.md                       ✅
requirements.txt constraints.txt cdn_config.json             ✅
builtin-it-tiku/ builtin-gaokao/                             ✅
1/ → static/uploads/（信息科技课程资源，约 187MB）            ✅
wheels-linux/ installer.sh version.txt license-v6.0.txt      ✅
instance/ data/ logs/ backups/ Introduction/（空目录）        ✅（仅空目录）
tests/ pack/ venv/ .git/ tools/e2e_* tools/review_*          ❌
tools/ketcher-app/ docs/*审查*报告                            ❌
run_zh.bat itstudy_service.py（Windows 专属，不入 Ubuntu 包） ❌
```

> 与 Windows 通道的差异：`run_zh.bat`、`itstudy_service.py`、`pack/` 不入
> Ubuntu 包；`Introduction` 插件目录预建为空（插件单独分发，解压后重启服务
> 生效，同 Windows 通道约定）。

## 六、编码陷阱（构建脚本已自动校验，此处说明原因）

1. **tar 必须用 Git 的 GNU tar（MSYS 版）**：System32 的 bsdtar 在中文 Windows
   上用 ANSI 代码页（GBK）把文件名写进归档——实测归档内中文名全部乱码，
   目标机解压出来是坏文件名。构建脚本对归档做 **UTF-8 名校验**，失败直接报错
2. **GNU tar 只传相对路径**：从 PowerShell 直接调 GNU tar 时，`F:\...` 风格
   绝对路径会被 MSYS 运行时当远程主机（冒号语法）解析失败
3. **`run-header.sh` 保持纯 ASCII + LF**：它是字节拼接的头部，awk 按行号定位
   归档边界；脚本会校验其无 CRLF、以换行结尾、marker 行是最后一行
4. **`.ps1` 必须带 UTF-8 BOM**：PowerShell 5.1 解析无 BOM 的 UTF-8 脚本会
   按 ANSI 码页误读中文注释直接报语法错误
5. **payload 内所有 shell/systemd 文件必须 LF**：systemd 不接受 CRLF；构建
   脚本对 `installer.sh`、`*.service`、`*.timer`、nginx conf 等逐一校验

## 七、发布前检查（逐项确认）

- [ ] `app/config.py` 的 `APP_VERSION` 已升版（安装包文件名跟随）
- [ ] `constraints.txt` 为最新验证过的钉死版本；`pack\wheels-linux` 下载无缺失（见构建日志）
- [ ] `builtin-it-tiku\mock_exams.json`（21 套）、`builtin-gaokao\gaokao.db.gz`、`1\` 已就绪
- [ ] 构建日志无 `警告: wheels-linux 缺失`、无 `非 UTF-8 文件名` 报错
- [ ] `-SelfTest` 冒烟测试通过（Git Bash 内真实解压 + `--version` 输出正确版本）
- [ ] 产物 `.run` 与 `.sha256` 一并交付；sha256 与文档/升级记录一致
- [ ] （有条件的）在 Ubuntu 22.04 / 24.04 虚拟机上实测安装、升级、卸载三流程

## 八、安装后验证清单（在目标机执行）

```bash
sudo bash ITstudy-vX.Y.Z-Setup-Ubuntu-x64.run   # 向导安装
systemctl status itstudy                        # active (running)
curl http://127.0.0.1:8000/api/healthz          # 200
systemctl restart itstudy && systemctl stop itstudy && systemctl start itstudy  # 停止/启动闭环
curl -I http://<服务器IP>/                       # 配 nginx 时 200
```

升级验证：再跑一遍 `.run`，确认 `instance/deploy.conf`、上传文件、登录态
（secret_key）不变；卸载验证：`--uninstall` 后 `systemctl status itstudy`
报不存在、数据目录按选择保留/删除。

## 九、常见问题

| 症状 | 原因与解决 |
|------|------------|
| `tar: Cannot connect to F: resolve failed` | 用了 System32 bsdtar 或 GNU tar 被传了 Windows 风格绝对路径——构建脚本已规避；手工打包时用相对路径 |
| 归档内中文文件名乱码 | 用了 System32 bsdtar（GBK 缺陷）——必须用 Git 的 GNU tar；构建脚本有 UTF-8 校验兜底 |
| `__ITSTUDY_ARCHIVE_BELOW__: command not found` | `run-header.sh` 的 marker 行前没有 `exit`——已修复并加了冒烟测试守住 |
| 目标机离线安装失败 | `wheels-linux` 不完整（构建日志有缺失列表）——补下载后重新构建 |
| 目标机报 `python3.11` 装不上 | 未启用 universe 源（22.04/24.04 的 3.11 在 universe）；或按部署文档加 deadsnakes PPA |
| pip 下载某包报 "No matching distribution" | 该包未发布所选 manylinux 平台的 wheel——构建脚本已逐包 2_28→2_17 回退；仍失败则此版本无 Linux wheel，需升/降 constraints 版本 |

## 十、授权声明

ITstudy v6.3.1 版权所有 (C) 2025-2026 YINJUN。仅授权个人使用，非商业用途。
本项目基于 GNU GPL v3.0 协议开源；再分发须保留版权与许可声明，并按 GPL v3.0 提供对应源码。
