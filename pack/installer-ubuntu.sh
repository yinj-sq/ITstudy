#!/usr/bin/env bash
# ============================================================
# ITstudy Ubuntu 交互式安装向导（.run 自解压安装包内嵌脚本）
#
# 由 run 包头部脚本解压后调用，本脚本与解压出的应用资产同目录。
# 支持两种模式：
#   安装/升级：sudo bash ITstudy-vX.Y.Z-Setup-Ubuntu-x64.run
#   卸载     ：sudo bash ITstudy-vX.Y.Z-Setup-Ubuntu-x64.run --uninstall
#
# 安装向导流程：授权许可 → 安装目录 → PostgreSQL（已有/本机新装/跳过）
# → 管理员初始密码 → nginx 反代 → 每日定时备份 → 确认执行。
# 依赖安装离线优先（wheels-linux/，按 constraints.txt 钉版本），
# 离线包缺失/不完整时自动回退在线镜像（清华 → 官方 PyPI）。
# 重复运行 = 升级安装：先停服务，覆盖代码后重装依赖并启动，
# instance/static 上传数据/data/logs 原样保留。
# 完整说明见 docs/Ubuntu裸机部署.md 与 pack/Ubuntu封装说明.md
# ============================================================
set -euo pipefail

PAYLOAD_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(sed -n 's/^ITSTUDY_VERSION=//p' "$PAYLOAD_DIR/version.txt" 2>/dev/null || echo '未知')"

APP_DIR="/opt/itstudy"
ENV_FILE="/etc/itstudy/itstudy.env"
SERVICE_USER="itstudy"
UNIT_DIR="/etc/systemd/system"
NGINX_AVAILABLE="/etc/nginx/sites-available"
NGINX_ENABLED="/etc/nginx/sites-enabled"
PIP_MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"

# 安装日志（与 Windows 安装器的 logs\install-*.log 同思路，便于排障）
LOG_FILE=""

log()  { echo "[ITstudy] $*"; [ -n "$LOG_FILE" ] && echo "[ITstudy] $(date '+%F %T') $*" >> "$LOG_FILE" || true; }
warn() { echo "[ITstudy][警告] $*" >&2; [ -n "$LOG_FILE" ] && echo "[ITstudy][警告] $(date '+%F %T') $*" >> "$LOG_FILE" || true; }
die()  { echo "[ITstudy][错误] $*" >&2; exit 1; }

# ── 交互输入辅助：优先从终端读（sudo 后 stdin 仍可能是管道）──
prompt() {  # prompt <提示> <默认值> → 输出到 REPLY
    local text="$1" default="$2"
    printf '%s' "$text"
    [ -n "$default" ] && printf ' [%s]' "$default"
    printf ': '
    if [ -c /dev/tty ]; then
        read -r REPLY < /dev/tty || die "输入流结束"
    else
        read -r REPLY || die "输入流结束（非交互环境请预置配置后重试）"
    fi
    REPLY="${REPLY:-$default}"
}

prompt_secret() {  # prompt_secret <提示> → 不回显输入
    local text="$1"
    printf '%s: ' "$text"
    if [ -c /dev/tty ]; then
        read -rs REPLY < /dev/tty || die "输入流结束"
    else
        read -rs REPLY || die "输入流结束"
    fi
    echo
}

confirm() {  # confirm <提示> [默认y/n] → 返回 0/1
    local text="$1" default="${2:-}"
    local ans
    prompt "$text" "$default"
    ans="$REPLY"
    case "$ans" in
        y|Y|yes|YES) return 0 ;;
        n|N|no|NO)   return 1 ;;
        *) warn "请输入 y 或 n"; confirm "$text" "$default" ;;
    esac
}

rand_hex() { head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n'; }

# ── 卸载模式 ────────────────────────────────────────────────
do_uninstall() {
    echo
    echo "==== ITstudy v$VERSION 卸载 ===="
    if [ ! -e "$APP_DIR" ] && ! systemctl list-unit-files itstudy.service >/dev/null 2>&1; then
        die "未检测到已安装的 ITstudy（$APP_DIR 不存在）"
    fi
    if command -v systemctl >/dev/null; then
        for unit in itstudy.service itstudy-backup.timer itstudy-backup.service; do
            systemctl list-unit-files "$unit" >/dev/null 2>&1 \
                && systemctl disable --now "$unit" >/dev/null 2>&1 || true
        done
        rm -f "$UNIT_DIR"/itstudy.service "$UNIT_DIR"/itstudy-backup.service \
              "$UNIT_DIR"/itstudy-backup.timer
        systemctl daemon-reload
    fi
    rm -f "$NGINX_ENABLED/itstudy.conf" "$NGINX_AVAILABLE/itstudy.conf"
    if command -v nginx >/dev/null && systemctl is-active --quiet nginx 2>/dev/null; then
        nginx -t >/dev/null 2>&1 && systemctl reload nginx || true
    fi
    if confirm "是否同时删除运行数据（instance 密钥/配置、上传文件、日志等）？删除后重装将恢复出厂状态 [y/N]" "n"; then
        rm -rf "$APP_DIR"
        log "已删除安装目录（含运行数据）: $APP_DIR"
    else
        log "保留安装目录与运行数据（重装后数据无损）: $APP_DIR"
    fi
    rm -f "$ENV_FILE"; rmdir /etc/itstudy 2>/dev/null || true
    if confirm "是否删除系统用户 $SERVICE_USER？ [y/N]" "n"; then
        id -u "$SERVICE_USER" >/dev/null 2>&1 && userdel "$SERVICE_USER" && log "已删除用户 $SERVICE_USER"
    fi
    echo "卸载完成。"
    exit 0
}

# ── 安装模式 ────────────────────────────────────────────────
case "${1:-}" in
    --uninstall) do_uninstall ;;
    --version)   echo "ITstudy v$VERSION"; exit 0 ;;
    --help|-h)   sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
esac

if [ "$(id -u)" -ne 0 ]; then
    echo "[ITstudy] 需要 root 权限，正在通过 sudo 重新执行 ..."
    exec sudo bash "$0" "$@"
fi
[ -f /etc/debian_version ] || die "本安装包面向 Ubuntu/Debian（systemd）"
command -v systemctl >/dev/null || die "未找到 systemctl"
export DEBIAN_FRONTEND=noninteractive

# ── 欢迎与授权许可 ──────────────────────────────────────────
echo
echo "================================================================"
echo "  ITstudy 智慧教学平台 v$VERSION  Ubuntu 安装向导"
echo "  支持 Ubuntu 22.04 / 24.04 x86_64（Python 3.11 + PostgreSQL）"
echo "================================================================"
echo
if [ -f "$PAYLOAD_DIR/license-v6.0.txt" ]; then
    if [ -c /dev/tty ]; then
        # 分页显示授权文本（无分页器时直接输出）
        if command -v less >/dev/null; then
            less -R "$PAYLOAD_DIR/license-v6.0.txt" < /dev/tty
        else
            cat "$PAYLOAD_DIR/license-v6.0.txt"
        fi
    fi
fi
if ! confirm "同意上述授权许可条款后继续安装？ [y/N]" "n"; then
    die "未同意授权许可，安装中止"
fi

# ── 升级检测 ────────────────────────────────────────────────
UPGRADE=0
if [ -f "$APP_DIR/version.txt" ]; then
    OLD_VERSION="$(sed -n 's/^ITSTUDY_VERSION=//p' "$APP_DIR/version.txt" 2>/dev/null || echo '未知')"
    echo
    echo "检测到已安装 ITstudy v$OLD_VERSION，本次将升级到 v$VERSION（保留全部运行数据）。"
    UPGRADE=1
fi

# ── 安装目录 ────────────────────────────────────────────────
prompt "安装目录" "$APP_DIR"
APP_DIR="$REPLY"
mkdir -p "$APP_DIR"

# ── PostgreSQL 配置 ─────────────────────────────────────────
DB_MODE=""        # existing | local | skip
DB_HOST="127.0.0.1"; DB_PORT="5432"; DB_USER="postgres"; DB_PASS=""; DB_NAME="itstudy"
if [ "$UPGRADE" -eq 1 ] && [ -f "$ENV_FILE" ]; then
    log "升级安装：沿用既有数据库配置（$ENV_FILE）"
    DB_MODE="existing"   # 复用环境文件，不再询问
else
    echo
    echo "---- 数据库配置 ----"
    echo "  1) 连接已有的 PostgreSQL（局域网数据库服务器或已装好的本机实例）"
    echo "  2) 在本机新装 PostgreSQL（自动创建 itstudy 数据库与账号）"
    echo "  3) 跳过，稍后手动配置"
    prompt "请选择 [1/2/3]" "1"
    case "$REPLY" in
        1) DB_MODE="existing" ;;
        2) DB_MODE="local" ;;
        3) DB_MODE="skip" ;;
        *) die "无效选择" ;;
    esac
fi

if [ "$DB_MODE" = "existing" ]; then
    prompt "数据库地址" "$DB_HOST"; DB_HOST="$REPLY"
    prompt "数据库端口" "$DB_PORT"; DB_PORT="$REPLY"
    prompt "数据库用户名" "$DB_USER"; DB_USER="$REPLY"
    prompt_secret "数据库密码（输入不回显）"; DB_PASS="$REPLY"
    prompt "数据库名" "$DB_NAME"; DB_NAME="$REPLY"
elif [ "$DB_MODE" = "local" ]; then
    prompt "数据库用户名（将自动创建）" "itstudy"; DB_USER="$REPLY"
    prompt_secret "数据库密码（将自动创建，输入不回显）"; DB_PASS="$REPLY"
    [ -n "$DB_PASS" ] || die "本机新装 PostgreSQL 必须设置数据库密码"
    prompt "数据库名（将自动创建）" "$DB_NAME"; DB_NAME="$REPLY"
fi

# ── 管理员初始密码 ──────────────────────────────────────────
ADMIN_INIT_PASSWORD=""
if [ "$UPGRADE" -eq 0 ]; then
    echo
    prompt_secret "文件管理员初始密码（可留空：留空则随机生成，安装完成后写入 admin_account.initial.txt）"
    ADMIN_INIT_PASSWORD="$REPLY"
fi

# ── nginx 与定时备份 ────────────────────────────────────────
WITH_NGINX=0; SERVER_NAME="_"; LISTEN_PORT="80"
if confirm "安装并配置 nginx 反向代理（推荐，80 端口对外服务）？ [Y/n]" "y"; then
    WITH_NGINX=1
    prompt "对外域名或 IP（nginx server_name，多值空格分隔，留空=不校验 Host）" ""
    SERVER_NAME="${REPLY:-_}"
    prompt "nginx 监听端口" "$LISTEN_PORT"; LISTEN_PORT="$REPLY"
fi
WITH_BACKUP_TIMER=0
if confirm "启用每日数据库定时备份（systemd timer，每日 02:30）？ [y/N]" "n"; then
    WITH_BACKUP_TIMER=1
fi

# ── 确认执行 ────────────────────────────────────────────────
echo
echo "---- 安装摘要 ----"
echo "  动作      : $([ "$UPGRADE" -eq 1 ] && echo "升级（v$OLD_VERSION → v$VERSION）" || echo "全新安装 v$VERSION")"
echo "  安装目录  : $APP_DIR"
case "$DB_MODE" in
    existing) echo "  数据库    : 已有实例 $DB_HOST:$DB_PORT/$DB_NAME（用户 $DB_USER）" ;;
    local)    echo "  数据库    : 本机新装 PostgreSQL，创建 $DB_NAME/$DB_USER" ;;
    skip)     echo "  数据库    : 跳过（稍后编辑 $ENV_FILE 手动配置）" ;;
esac
echo "  nginx     : $([ "$WITH_NGINX" -eq 1 ] && echo "是（$LISTEN_PORT 端口，server_name: $SERVER_NAME）" || echo "否（直连应用 8000 端口）")"
echo "  定时备份  : $([ "$WITH_BACKUP_TIMER" -eq 1 ] && echo "是" || echo "否")"
echo
if ! confirm "确认开始$([ "$UPGRADE" -eq 1 ] && echo "升级" || echo "安装")？ [Y/n]" "y"; then
    die "已取消"
fi

# ══════════════ 执行阶段 ══════════════
mkdir -p "$APP_DIR/logs"
LOG_FILE="$APP_DIR/logs/install-ubuntu.log"
: > "$LOG_FILE"
log "ITstudy v$VERSION 安装开始（升级=$UPGRADE）"

# ── 1. 基础系统依赖 ────────────────────────────────────────
log "检查系统依赖 ..."
apt-get update -y >/dev/null
if ! command -v python3.11 >/dev/null; then
    log "安装 python3.11 + venv ..."
    apt-get install -y python3.11 python3.11-venv >/dev/null \
        || die "python3.11 安装失败：请启用 universe 源（add-apt-repository universe），或按 docs/Ubuntu裸机部署.md 添加 deadsnakes PPA"
fi
apt-get install -y tzdata ca-certificates curl >/dev/null
if [ "$WITH_NGINX" -eq 1 ]; then
    log "安装 nginx ..."
    apt-get install -y nginx >/dev/null || die "nginx 安装失败"
fi
if [ "$DB_MODE" = "local" ]; then
    log "安装 PostgreSQL（发行版自带版本，客户端与服务端一致）..."
    apt-get install -y postgresql >/dev/null || die "PostgreSQL 安装失败"
fi

# ── 2. 运行用户与目录 ──────────────────────────────────────
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --shell /usr/sbin/nologin --home-dir "$APP_DIR" "$SERVICE_USER"
    log "已创建系统用户 $SERVICE_USER"
fi

# 升级时先停服务（文件占用/连接收尾），数据目录（instance/static/data/logs）不触碰
if [ "$UPGRADE" -eq 1 ] && systemctl is-active --quiet itstudy 2>/dev/null; then
    log "停止旧服务 ..."
    systemctl stop itstudy
fi

log "复制应用文件 → $APP_DIR"
cp -a "$PAYLOAD_DIR"/. "$APP_DIR/"

# ── 3. 本机 PostgreSQL：创建角色与数据库 ────────────────────
if [ "$DB_MODE" = "local" ]; then
    log "创建数据库角色与库 ..."
    systemctl enable --now postgresql >/dev/null 2>&1 || true
    ESC_PASS="${DB_PASS//\'/\'\'}"
    runuser -u postgres -- psql -v ON_ERROR_STOP=1 -tAc \
        "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1 \
        || runuser -u postgres -- psql -v ON_ERROR_STOP=1 \
            -c "CREATE ROLE \"$DB_USER\" LOGIN PASSWORD '$ESC_PASS'"
    runuser -u postgres -- psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" \
        | grep -q 1 \
        || runuser -u postgres -- createdb -O "$DB_USER" "$DB_NAME"
fi

# ── 4. Python 虚拟环境与依赖（离线优先 → 在线回退）──────────
if [ ! -x "$APP_DIR/venv/bin/python" ]; then
    log "创建虚拟环境 ..."
    python3.11 -m venv "$APP_DIR/venv"
fi
log "安装 Python 依赖（按 constraints.txt 钉版本）..."
PIP="$APP_DIR/venv/bin/pip"
"$PIP" install --upgrade pip >/dev/null
if ! "$PIP" install --no-index --find-links "$APP_DIR/wheels-linux" \
        -r "$APP_DIR/requirements.txt" -c "$APP_DIR/constraints.txt" >/dev/null 2>>"$LOG_FILE"; then
    warn "离线 wheels 安装失败（详见 $LOG_FILE），回退在线安装（清华镜像）..."
    if ! "$PIP" install -i "$PIP_MIRROR" -r "$APP_DIR/requirements.txt" \
            -c "$APP_DIR/constraints.txt" >>"$LOG_FILE" 2>&1; then
        warn "清华镜像安装失败，回退官方 PyPI ..."
        "$PIP" install -r "$APP_DIR/requirements.txt" -c "$APP_DIR/constraints.txt" \
            >>"$LOG_FILE" 2>&1 || die "依赖安装失败，详见 $LOG_FILE"
    fi
fi

# ── 5. 数据库连通性验证（失败可重试，最多 3 次）─────────────
if [ "$DB_MODE" != "skip" ]; then
    for attempt in 1 2 3; do
        log "验证数据库连接（第 $attempt 次）..."
        if DB_HOST="$DB_HOST" DB_PORT="$DB_PORT" DB_USER="$DB_USER" \
           DB_PASS="$DB_PASS" DB_NAME="$DB_NAME" \
           "$APP_DIR/venv/bin/python" - <<'PYEOF'
import os, sys
import psycopg2
try:
    psycopg2.connect(host=os.environ['DB_HOST'], port=os.environ['DB_PORT'],
                     user=os.environ['DB_USER'], password=os.environ['DB_PASS'],
                     dbname='postgres', connect_timeout=8).close()
    print('OK')
except Exception as e:
    print(f'FAIL: {e}', file=sys.stderr)
    sys.exit(1)
PYEOF
        then
            break
        fi
        if [ "$attempt" -eq 3 ]; then
            die "数据库连接验证失败（已重试 3 次）。请检查地址/账号/密码后重新运行安装。"
        fi
        prompt_secret "连接失败，请重新输入数据库密码（回车保留原值）"
        [ -n "$REPLY" ] && DB_PASS="$REPLY"
        prompt "数据库地址" "$DB_HOST"; DB_HOST="$REPLY"
        prompt "数据库端口" "$DB_PORT"; DB_PORT="$REPLY"
        prompt "数据库用户名" "$DB_USER"; DB_USER="$REPLY"
    done
fi

# ── 6. pg_dump 客户端检查（管理端备份页依赖）───────────────
if [ "$DB_MODE" = "local" ]; then
    # 本机新装：postgresql 包已带同版本客户端
    log "pg_dump 客户端: $(command -v pg_dump) ($(pg_dump --version | awk '{print $NF}'))"
elif command -v pg_dump >/dev/null; then
    log "pg_dump 客户端: $(command -v pg_dump) ($(pg_dump --version | awk '{print $NF}'))"
else
    warn "未检测到 pg_dump：管理端「备份数据库」功能不可用。可执行 apt-get install postgresql-client"
    warn "（远程数据库的客户端主版本须不低于服务端，否则备份报错）"
fi

# ── 7. 环境文件 /etc/itstudy/itstudy.env ───────────────────
log "写入环境文件 $ENV_FILE"
mkdir -p /etc/itstudy
if [ "$UPGRADE" -eq 0 ] || [ ! -f "$ENV_FILE" ]; then
    umask 077
    {
        echo "# ITstudy 运行环境（systemd EnvironmentFile，root 读取后注入服务进程）"
        echo "# 优先级：环境变量 > postgresql.txt > 内置默认值"
        [ "$DB_MODE" != "skip" ] && {
            echo "DB_HOST=$DB_HOST"; echo "DB_PORT=$DB_PORT"
            echo "DB_USER=$DB_USER"; echo "DB_PASS=$DB_PASS"; echo "DB_NAME=$DB_NAME"
        }
        echo "PORT=8000"
        echo "TZ=Asia/Shanghai"
        echo "# 文件管理员账号固定到 instance（升级/重装不丢）"
        echo "ADMIN_ACCOUNT_FILE=$APP_DIR/instance/admin_account.txt"
        [ -n "$ADMIN_INIT_PASSWORD" ] && echo "ADMIN_INIT_PASSWORD=$ADMIN_INIT_PASSWORD"
    } > "$ENV_FILE"
else
    log "升级安装：保留既有环境文件配置"
    for kv in "PORT=8000" "TZ=Asia/Shanghai" "ADMIN_ACCOUNT_FILE=$APP_DIR/instance/admin_account.txt"; do
        key="${kv%%=*}"
        grep -q "^$key=" "$ENV_FILE" || echo "$kv" >> "$ENV_FILE"
    done
fi
chmod 600 "$ENV_FILE"

# ── 8. systemd 服务 ────────────────────────────────────────
install_unit() {
    if [ "$APP_DIR" != "/opt/itstudy" ]; then
        sed "s|/opt/itstudy|$APP_DIR|g" "$PAYLOAD_DIR/deploy/ubuntu/$1" > "$UNIT_DIR/$2"
    else
        cp "$PAYLOAD_DIR/deploy/ubuntu/$1" "$UNIT_DIR/$2"
    fi
}
install_unit itstudy.service itstudy.service
if [ "$WITH_BACKUP_TIMER" -eq 1 ]; then
    install_unit itstudy-backup.service itstudy-backup.service
    install_unit itstudy-backup.timer itstudy-backup.timer
    systemctl enable --now itstudy-backup.timer
    log "定时备份已启用（每日 02:30，systemctl list-timers 可查）"
fi
systemctl daemon-reload
systemctl enable itstudy.service
systemctl restart itstudy.service

# ── 9. nginx 反向代理 ──────────────────────────────────────
if [ "$WITH_NGINX" -eq 1 ]; then
    log "配置 nginx 反向代理 ..."
    mkdir -p "$NGINX_AVAILABLE" "$NGINX_ENABLED"
    PROXY_SECRET="$(grep -m1 '^PROXY_SECRET=' "$ENV_FILE" 2>/dev/null | cut -d= -f2- || true)"
    if [ -z "$PROXY_SECRET" ]; then
        PROXY_SECRET="$(rand_hex)"
        echo "PROXY_SECRET=$PROXY_SECRET" >> "$ENV_FILE"
        echo "TRUST_PROXY_HEADERS=1" >> "$ENV_FILE"
    fi
    sed -e "s|REPLACE_WITH_RANDOM_PROXY_SECRET|$PROXY_SECRET|" \
        -e "s|root /opt/itstudy;|root $APP_DIR;|" \
        -e "s|listen 80 default_server;|listen $LISTEN_PORT default_server;|" \
        -e "s|server_name _;|server_name $SERVER_NAME;|" \
        "$PAYLOAD_DIR/deploy/ubuntu/nginx-itstudy.conf" > "$NGINX_AVAILABLE/itstudy.conf"
    ln -sf "$NGINX_AVAILABLE/itstudy.conf" "$NGINX_ENABLED/itstudy.conf"
    rm -f "$NGINX_ENABLED/default"
    nginx -t || die "nginx 配置校验失败：请检查 $NGINX_AVAILABLE/itstudy.conf"
    systemctl reload nginx || systemctl start nginx
fi

# ── 10. 健康检查 ───────────────────────────────────────────
log "等待应用就绪（最多 120s，含数据库连接与建表迁移）..."
ok=0
for _ in $(seq 1 60); do
    if curl -fsS -o /dev/null http://127.0.0.1:8000/api/healthz 2>/dev/null; then
        ok=1; break
    fi
    sleep 2
done

# ── 11. 完成提示 ───────────────────────────────────────────
echo
if [ "$ok" -eq 1 ]; then
    log "安装完成，应用已就绪 ✓"
else
    warn "健康检查超时：查看 journalctl -u itstudy -n 50 与 $APP_DIR/logs/app.log"
fi
echo
echo "==== ITstudy v$VERSION 安装完成 ===="
[ "$WITH_NGINX" -eq 1 ] \
    && echo "  访问入口      : http://<服务器IP>:$LISTEN_PORT" \
    || echo "  访问入口      : http://<服务器IP>:8000"
echo "  服务管理      : systemctl status|restart|stop itstudy"
echo "  运行日志      : $APP_DIR/logs/app.log（或 journalctl -u itstudy）"
[ "$UPGRADE" -eq 0 ] && echo "  管理员初始密码: $APP_DIR/admin_account.initial.txt（首次登录成功后自动删除）"
echo "  部署调优参数  : $APP_DIR/instance/deploy.conf"
echo "  卸载          : sudo bash 本安装包路径 --uninstall"
echo "  完整文档      : $APP_DIR/docs/Ubuntu裸机部署.md"
echo
exit 0
