# ============================================================
# ITstudy Ubuntu 安装包构建脚本（.run 自解压安装器）
#
# 在 Windows 构建机上运行（PowerShell 5.1+），产物：
#   pack\ITstudy-vX.Y.Z-Setup-Ubuntu-x64.run        自解压安装包
#   pack\ITstudy-vX.Y.Z-Setup-Ubuntu-x64.run.sha256 校验和
#
# 用法：
#   & .\pack\build-installer-ubuntu.ps1              # 完整构建
#   & .\pack\build-installer-ubuntu.ps1 -SkipWheelDownload  # 复用已有 wheels-linux
#   & .\pack\build-installer-ubuntu.ps1 -SelfTest    # 构建后在本机 bash 冒烟验证
#
# 与 Windows 安装包（build-installer.ps1 + NSIS）同口径：
#   - 版本单源 app/config.py 的 APP_VERSION
#   - 交付依赖按 constraints.txt 钉版本（Linux wheels: cp311 + manylinux）
#   - 打包前重新生成模拟卷种子、校准 .gz 预压缩副本
#   - 只打包"代码和资源"，不打包运行数据/e2e/review/审查报告
# 完整说明见 pack/Ubuntu封装说明.md
# ============================================================
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = Resolve-Path (Join-Path $ScriptDir "..")

# ── 版本单源：app/config.py 的 APP_VERSION ──────────────────
$cfgPath = Join-Path $RepoRoot "app\config.py"
$vm = Select-String -Path $cfgPath -Pattern "APP_VERSION = '([^']+)'" | Select-Object -First 1
if (-not $vm) { throw "APP_VERSION not found in app/config.py" }
$Version = $vm.Matches[0].Groups[1].Value
Write-Host "Version: $Version (from app/config.py)"

$OutName = "ITstudy-v$Version-Setup-Ubuntu-x64.run"
$OutPath = Join-Path $ScriptDir $OutName
$BuildDir = Join-Path $ScriptDir "build\ubuntu"
$PayloadDir = Join-Path $BuildDir "payload"
$TarPath = Join-Path $BuildDir "payload.tar.gz"
$WheelsDir = Join-Path $ScriptDir "wheels-linux"
$LogFile = Join-Path $ScriptDir "build-ubuntu.log"
$SkipWheels = $args -contains "-SkipWheelDownload"
$DoSelfTest = $args -contains "-SelfTest"

function Log($msg) {
    Write-Host $msg
    Add-Content -Path $LogFile -Value "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')  $msg" -Encoding UTF8
}
if (Test-Path $LogFile) { Remove-Item $LogFile -Force }
Log "==== ITstudy v$Version Ubuntu .run 构建开始 ===="
Log "Repo root: $RepoRoot"

# ── 预检：python / tar / robocopy ───────────────────────────
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { throw "python 不在 PATH（构建需要 Python 运行种子生成/预压缩工具）" }
# tar 选择：必须用 Git 的 GNU tar（MSYS 版按 UTF-8 写归档文件名）。
# System32 的 bsdtar 在中文 Windows 上用 ANSI 代码页（GBK）写文件名——
# 实测归档内中文名全部乱码，目标机解压出来是坏文件名，禁用。
# 无 Git 时回退 python tarfile（UTF-8 安全，但压缩较慢）。
$gnuTarCandidates = @(
    "C:\Program Files\Git\usr\bin\tar.exe",
    (Join-Path ${env:ProgramFiles(x86)} "Git\usr\bin\tar.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Git\usr\bin\tar.exe")
)
$tar = $null
foreach ($c in $gnuTarCandidates) { if (Test-Path $c) { $tar = $c; break } }
if (-not $tar) {
    $g = Get-Command tar.exe -ErrorAction SilentlyContinue | Where-Object { $_.Source -match 'Git' } | Select-Object -First 1
    if ($g) { $tar = $g.Source }
}
$usePythonTar = $false
if (-not $tar) {
    $usePythonTar = $true
    Log "警告: 未找到 Git 的 GNU tar，回退 python tarfile（UTF-8 安全，压缩较慢）"
} else {
    Log "tar (GNU/UTF-8): $tar"
}
if (-not (Get-Command robocopy.exe -ErrorAction SilentlyContinue)) { throw "robocopy 不可用" }
Log "python: $py"
Log "tar: $tar"

# ── 构建资产预检（缺内置资源时告警，不阻断）───────────────
foreach ($asset in @("builtin-it-tiku\bank.json", "builtin-it-tiku\mock_exams.json",
                     "builtin-gaokao\gaokao.db.gz", "1")) {
    if (-not (Test-Path (Join-Path $RepoRoot $asset))) {
        Log "警告: 缺少构建资产 $asset（对应内置资源不会随包分发）"
    }
}

# ── 随包种子与预压缩副本（与 Windows 构建同两步）────────────
Log "Generating mock exam seed ..."
& $py -X utf8 (Join-Path $RepoRoot "tools\create_it_mock_exams.py") --export-json
if ($LASTEXITCODE -ne 0) { throw "create_it_mock_exams.py failed" }
Log "Refreshing precompressed .gz copies ..."
& $py -X utf8 (Join-Path $RepoRoot "tools\precompress_static.py") --refresh-only
if ($LASTEXITCODE -ne 0) { throw "precompress_static.py failed" }

# ── Linux 离线 wheels（cp311 + manylinux，与 Docker 同组钉死版本）──
# 从 constraints.txt 过滤掉 pywin32（sys_platform == 'win32'），其余全部
# 钉死版本即为完整依赖闭包，--no-deps 逐项下载，不依赖构建机平台解析。
if (-not $SkipWheels) {
    Log "Downloading Linux wheels to pack\wheels-linux ..."
    $linuxReqs = Join-Path $BuildDir "_linux_reqs.txt"
    New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
    Set-Content -Path $linuxReqs -Value "" -Encoding ascii
    Get-Content (Join-Path $RepoRoot "constraints.txt") -Encoding UTF8 | ForEach-Object {
        if ($_ -match '^\s*[A-Za-z0-9_.-]+==[^\s;]+' -and $_ -notmatch 'sys_platform') {
            Add-Content -Path $linuxReqs -Value $matches[0].Trim() -Encoding ascii
        }
    }
    # 依赖的 manylinux 平台覆盖不一（实测：greenlet 3.5+ 只发 2_28=glibc 2.28+，
    # brotli 只发 2014/2_17）。逐包下载：先 2_28，失败回退 2_17——
    # 2_17 wheel 在 glibc 更高的系统上同样可运行，混装无兼容性问题
    # （本项目文档支持 Ubuntu 22.04/24.04，glibc ≥ 2.35）。
    if (Test-Path $WheelsDir) { Remove-Item $WheelsDir -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $WheelsDir | Out-Null
    $missing = @()
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    foreach ($req in (Get-Content $linuxReqs -Encoding ascii | Where-Object { $_ -match '\S' })) {
        $ok = $false
        foreach ($plat in @("manylinux_2_28_x86_64", "manylinux_2_17_x86_64")) {
            & $py -m pip download $req --no-deps --only-binary=:all: `
                --platform $plat --implementation cp --abi cp311 --python-version 311 `
                -d $WheelsDir 2>&1 | Out-Null
            if ($LASTEXITCODE -eq 0) { $ok = $true; break }
        }
        if (-not $ok) { $missing += $req }
    }
    $ErrorActionPreference = $prevEap
    if ($missing.Count -gt 0) {
        Log "警告: 以下依赖未找到 Linux wheel（目标机离线安装会回退在线镜像）:"
        $missing | ForEach-Object { Log "  - $_" }
    } else {
        Log "Linux wheels 就绪（$((Get-ChildItem $WheelsDir -Filter *.whl).Count) 个，cp311，2_28 优先/2_17 回退）"
        # 清理与 constraints 不一致的旧 wheel（同 Windows 构建脚本逻辑）
        $pins = @{}
        Get-Content (Join-Path $RepoRoot "constraints.txt") -Encoding UTF8 | ForEach-Object {
            if ($_ -match '^\s*([A-Za-z0-9_.-]+)==([^\s;]+)') {
                $pins[$matches[1].ToLower().Replace('_', '-')] = $matches[2]
            }
        }
        Get-ChildItem $WheelsDir -Filter *.whl | ForEach-Object {
            $parts = $_.Name.Split('-')
            if ($parts.Count -lt 2) { return }
            $name = $parts[0].ToLower().Replace('_', '-')
            if ($pins.ContainsKey($name) -and $pins[$name] -ne $parts[1]) {
                Log "Removing stale wheel: $($_.Name)"
                Remove-Item $_.FullName -Force
            }
        }
    }
} else {
    Log "-SkipWheelDownload：复用现有 pack\wheels-linux（若存在）"
}

# ── 组装 payload 暂存目录 ───────────────────────────────────
Log "Assembling payload ..."
if (Test-Path $PayloadDir) { Remove-Item $PayloadDir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $PayloadDir | Out-Null

function Copy-Tree($src, $dst, $excludeNames) {
    $args = @($src, $dst, "/E", "/MT:16", "/NFL", "/NDL", "/NJH", "/NJS", "/NP")
    foreach ($n in $excludeNames) { $args += "/XD"; $args += $n }
    & robocopy.exe @args | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy failed: $src (exit $LASTEXITCODE)" }
}

# 应用代码与资产（与 Dockerfile/.dockerignore 同口径：运行数据一律不带）
Copy-Tree (Join-Path $RepoRoot "app")        (Join-Path $PayloadDir "app")        @("__pycache__")
Copy-Tree (Join-Path $RepoRoot "templates")  (Join-Path $PayloadDir "templates")  @("__pycache__")
Copy-Tree (Join-Path $RepoRoot "migrations") (Join-Path $PayloadDir "migrations") @("__pycache__")
Copy-Tree (Join-Path $RepoRoot "frontend")   (Join-Path $PayloadDir "frontend")   @("__pycache__")
Copy-Tree (Join-Path $RepoRoot "docs")       (Join-Path $PayloadDir "docs")       @()
Copy-Tree (Join-Path $RepoRoot "tools")      (Join-Path $PayloadDir "tools")      @("ketcher-app", "__pycache__")
Copy-Tree (Join-Path $RepoRoot "deploy")     (Join-Path $PayloadDir "deploy")     @()
Copy-Tree (Join-Path $RepoRoot "static")     (Join-Path $PayloadDir "static")     @("__pycache__")
if (Test-Path (Join-Path $RepoRoot "builtin-it-tiku")) {
    Copy-Tree (Join-Path $RepoRoot "builtin-it-tiku") (Join-Path $PayloadDir "builtin-it-tiku") @()
}
if (Test-Path (Join-Path $RepoRoot "builtin-gaokao")) {
    Copy-Tree (Join-Path $RepoRoot "builtin-gaokao") (Join-Path $PayloadDir "builtin-gaokao") @()
}
foreach ($f in @("entrypoint.py", "app.py", "LICENSE", "README.md",
                 "requirements.txt", "constraints.txt", "cdn_config.json")) {
    Copy-Item (Join-Path $RepoRoot $f) $PayloadDir
}

# static 下的运行期上传目录：删除内容、重建空目录（打包边界原则）
foreach ($d in @("uploads", "homework", "submissions", "chunks", "question_img")) {
    $p = Join-Path $PayloadDir "static\$d"
    if (Test-Path $p) { Remove-Item $p -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $p | Out-Null
}
# 其余运行期目录（安装后由应用惰性创建兜底，这里与 Windows 安装器一样预建）
foreach ($d in @("instance", "data", "logs", "backups", "Introduction")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $PayloadDir $d) | Out-Null
}
# 信息科技课程资源（1\ 目录）预置到 static\uploads，与 Windows 安装包同口径
if (Test-Path (Join-Path $RepoRoot "1")) {
    Log "Copying builtin courseware (1/) into static/uploads ..."
    Copy-Tree (Join-Path $RepoRoot "1") (Join-Path $PayloadDir "static\uploads") @()
} else {
    Log "警告: 1\ 课程资源目录不存在，安装包不含信息科技资源"
}
# 排除项（与 .dockerignore 同口径）
Get-ChildItem (Join-Path $PayloadDir "tools") -Filter "e2e_*.py" | Remove-Item -Force
Get-ChildItem (Join-Path $PayloadDir "tools") -Filter "review_*.py" | Remove-Item -Force
Get-ChildItem (Join-Path $PayloadDir "docs") -Filter "*审查*.md" | Remove-Item -Force
Get-ChildItem (Join-Path $PayloadDir "docs") -Filter "*复审*.md" | Remove-Item -Force
Get-ChildItem (Join-Path $PayloadDir "docs") -Filter "*评审*.md" | Remove-Item -Force
Get-ChildItem (Join-Path $PayloadDir "docs") -Filter "*评估*.md" | Remove-Item -Force

# 安装器脚本、授权文本、版本文件、离线 wheels
Copy-Item (Join-Path $ScriptDir "installer-ubuntu.sh") (Join-Path $PayloadDir "installer.sh")
Copy-Item (Join-Path $ScriptDir "license-v6.0.txt") $PayloadDir
[IO.File]::WriteAllText((Join-Path $PayloadDir "version.txt"),
    "ITSTUDY_VERSION=$Version`n", [Text.Encoding]::ASCII)
if (Test-Path $WheelsDir) {
    Copy-Tree $WheelsDir (Join-Path $PayloadDir "wheels-linux") @()
} else {
    Log "警告: wheels-linux 缺失，离线安装不可用（安装时回退在线镜像）"
}

# ── 行尾/编码安全检查（systemd 不认 CRLF；头文件必须 ASCII+LF）──
$badEol = @()
foreach ($rel in @("installer.sh", "deploy\ubuntu\itstudy.service",
                   "deploy\ubuntu\itstudy-backup.service", "deploy\ubuntu\itstudy-backup.timer",
                   "deploy\ubuntu\nginx-itstudy.conf", "deploy\ubuntu\install.sh",
                   "deploy\ubuntu\uninstall.sh", "entrypoint.py")) {
    $p = Join-Path $PayloadDir $rel
    if (-not (Test-Path $p)) { continue }
    $bytes = [IO.File]::ReadAllBytes($p)
    if ($bytes -contains 13) { $badEol += $rel }
}
if ($badEol.Count -gt 0) {
    throw "以下 payload 文件含 CRLF 行尾（必须 LF，systemd/bash 不接受 CR）: $($badEol -join ', ')"
}
$headerPath = Join-Path $ScriptDir "run-header.sh"
$hdr = [IO.File]::ReadAllBytes($headerPath)
if ($hdr.Length -eq 0) { throw "run-header.sh 为空" }
if ($hdr -contains 13) { throw "run-header.sh 含 CRLF 行尾（必须纯 LF）" }
if ($hdr[$hdr.Length - 1] -ne 10) { throw "run-header.sh 必须以换行结尾（marker 行是最后一行）" }

# ── tar 打包 payload ────────────────────────────────────────
Log "Packing payload (tar.gz) ..."
if (Test-Path $TarPath) { Remove-Item $TarPath -Force }
Push-Location $BuildDir
try {
    if (-not $usePythonTar) {
        # 相对路径调用：GNU tar 经 MSYS 运行时会把 F:\... 风格绝对路径
        # 当远程主机（冒号语法），相对路径无此问题
        & $tar -czf "payload.tar.gz" -C payload .
        if ($LASTEXITCODE -ne 0) { throw "tar failed (exit $LASTEXITCODE)" }
    } else {
        $tarPy = @'
import tarfile
t = tarfile.open('payload.tar.gz', 'w:gz', compresslevel=1)
t.add('payload', arcname='.', recursive=True)
t.close()
print('python tarfile done')
'@
        & $py -X utf8 -c $tarPy
        if ($LASTEXITCODE -ne 0) { throw "python tarfile failed (exit $LASTEXITCODE)" }
    }
    # 归档文件名 UTF-8 校验：任何非 UTF-8 名称（如 GBK）都会在目标机
    # 解压出乱码文件名，这里直接失败并给出原因
    $checkPy = @'
import sys, tarfile
t = tarfile.open('payload.tar.gz', 'r')
bad = []
for m in t.getmembers():
    try:
        m.name.encode('utf-8')
    except UnicodeEncodeError:
        bad.append(m.name)
if bad:
    print('NON-UTF8 NAMES:', len(bad), file=sys.stderr)
    for n in bad[:10]:
        print(repr(n), file=sys.stderr)
    sys.exit(1)
print('utf8 ok:', len(t.getmembers()), 'entries')
'@
    & $py -X utf8 -c $checkPy
    if ($LASTEXITCODE -ne 0) {
        throw "归档包含非 UTF-8 文件名（tar 工具编码缺陷）：请安装 Git for Windows 后重试"
    }
} finally { Pop-Location }

# ── 拼接自解压头 + payload → .run ───────────────────────────
Log "Assembling $OutName ..."
if (Test-Path $OutPath) { Remove-Item $OutPath -Force }
$fs = [IO.File]::Open($OutPath, [IO.FileMode]::CreateNew)
try {
    $fs.Write($hdr, 0, $hdr.Length)
    $src = [IO.File]::OpenRead($TarPath)
    try { $src.CopyTo($fs) } finally { $src.Dispose() }
} finally { $fs.Dispose() }

# ── SHA256 校验和（与 Windows 包同格式：裸哈希值）────────────
$hash = (Get-FileHash -Algorithm SHA256 $OutPath).Hash.ToLower()
[IO.File]::WriteAllText("$OutPath.sha256", "$hash`n", [Text.Encoding]::ASCII)

$sizeMb = [math]::Round((Get-Item $OutPath).Length / 1MB)
Log "构建完成: $OutPath（$sizeMb MB）"
Log "SHA256: $hash"

# ── 本机冒烟测试（Git Bash 模拟目标机解压与 --version）──────
if ($DoSelfTest) {
    $bash = (Get-Command bash -ErrorAction SilentlyContinue).Source
    if (-not $bash) { Log "警告: 未找到 bash，跳过冒烟测试"; return }
    & $bash -n (Join-Path $ScriptDir "installer-ubuntu.sh")
    if ($LASTEXITCODE -ne 0) { throw "installer-ubuntu.sh 语法错误" }
    $unixPath = $OutPath.Replace('\', '/')
    Log "Smoke test: bash '$unixPath' --version"
    # PS 5.1 会把原生程序 stderr 包装成 NativeCommandError，此处按退出码判断
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $out = & $bash -c "bash '$unixPath' --version" 2>&1 | Out-String
    $smokeExit = $LASTEXITCODE
    $ErrorActionPreference = $prevEap
    if ($smokeExit -ne 0) {
        throw "冒烟测试失败: $($out.Trim())"
    }
    if ($out -notmatch [regex]::Escape("v$Version")) {
        throw "冒烟测试输出版本不匹配: $($out.Trim())"
    }
    Log "冒烟测试通过: $($out.Trim())"
}
