#!/usr/bin/env bash
# ============================================================
# ITstudy Ubuntu 裸机部署脚本（在线安装，面向开发者/服务器管理员）
#
# 用法（在仓库根目录，root 下执行）：
#   sudo bash deploy/ubuntu/install.sh \
#       --db-host 127.0.0.1 --db-user postgres --db-pass 强口令 --db-name itstudy
#
# 常用参数（均可省略，省略时用默认值）：
#   --app-dir /opt/itstudy          安装目录（默认 /opt/itstudy）
#   --db-host/--db-port/--db-user/--db-pass/--db-name
#                                   数据库连接（写入 /etc/itstudy/itstudy.env）
#   --admin-init-password 口令      预置文件管理员初始密码（留空=随机，见安装后提示）
#   --with-nginx                    同时安装配置 nginx 反向代理
#   --server-name 域名或IP          nginx server_name（默认 _，多值用空格分隔）
#   --listen-port 80                nginx 监听端口
#   --with-backup-timer             安装每日定时备份（systemd timer）
#   --pip-index URL                 pip 镜像（默认清华；留空用官方 PyPI）
#   --no-service                    只装文件不装 systemd 服务（调试用）
#
# 重复执行 = 升级安装：先停服务，覆盖代码后重新安装依赖并启动，
# 保留 instance（密钥/配置）、static 上传数据、data、logs。
#
# 目标形态说明（与 .run 安装包/Docker 方案的关系）见 docs/Ubuntu裸机部署.md
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

APP_DIR="/opt/itstudy"
ENV_FILE="/etc/itstudy/itstudy.env"
SERVICE_USER="itstudy"
UNIT_DIR="/etc/systemd/system"
NGINX_AVAILABLE="/etc/nginx/sites-available"
NGINX_ENABLED="/etc/nginx/sites-enabled"

DB_HOST="127.0.0.1"; DB_PORT="5432"; DB_USER="postgres"; DB_PASS=""; DB_NAME="itstudy"
ADMIN_INIT_PASSWORD=""
WITH_NGINX=0; SERVER_NAME="_"; LISTEN_PORT="80"
WITH_BACKUP_TIMER=0
PIP_INDEX="https://pypi.tuna.tsinghua.edu.cn/simple"
NO_SERVICE=0

log()  { echo "[install] $*"; }
warn() { echo "[install][警告] $*" >&2; }
die()  { echo "[install][错误] $*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --app-dir) APP_DIR="$2"; shift 2 ;;
        --db-host) DB_HOST="$2"; shift 2 ;;
        --db-port) DB_PORT="$2"; shift 2 ;;
        --db-user) DB_USER="$2"; shift 2 ;;
        --db-pass) DB_PASS="$2"; shift 2 ;;
        --db-name) DB_NAME="$2"; shift 2 ;;
        --admin-init-password) ADMIN_INIT_PASSWORD="$2"; shift 2 ;;
        --with-nginx) WITH_NGINX=1; shift ;;
        --server-name) SERVER_NAME="$2"; shift 2 ;;
        --listen-port) LISTEN_PORT="$2"; shift 2 ;;
        --with-backup-timer) WITH_BACKUP_TIMER=1; shift ;;
        --pip-index) PIP_INDEX="$2"; shift 2 ;;
        --no-service) NO_SERVICE=1; shift ;;
        *) die "未知参数: $1（见脚本头部用法说明）" ;;
    esac
done

[ "$(id -u)" -eq 0 ] || die "需要 root 权限（sudo bash deploy/ubuntu/install.sh ...）"
command -v systemctl >/dev/null || die "未找到 systemctl，本脚本面向 Ubuntu 22.04/24.04（systemd）"

# ── 1. 基础系统依赖 ────────────────────────────────────────
log "检查系统依赖 ..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -y >/dev/null

# Python 3.11 + venv（应用与离线 wheels 均按 3.11 交付，与 Windows/Docker 通道一致）。
# 22.04/24.04 的 universe 源自带 python3.11；装不上时提示 deadsnakes PPA。
if ! command -v python3.11 >/dev/null; then
    log "安装 python3.11 + venv ..."
    apt-get install -y python3.11 python3.11-venv >/dev/null \
        || die "python3.11 安装失败：请启用 universe 源（add-apt-repository universe）或按 docs/Ubuntu裸机部署.md 添加 deadsnakes PPA"
fi
# tzdata：TZ 环境变量生效依赖它（签到窗口/课表节次按本地时间判定，缺了会偏 8 小时）
apt-get install -y tzdata ca-certificates >/dev/null
if [ "$WITH_NGINX" -eq 1 ]; then
    apt-get install -y nginx curl >/dev/null || die "nginx 安装失败"
else
    command -v curl >/dev/null || apt-get install -y curl >/dev/null
fi

# ── 2. 运行用户与目录 ──────────────────────────────────────
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --shell /usr/sbin/nologin --home-dir "$APP_DIR" "$SERVICE_USER"
    log "已创建系统用户 $SERVICE_USER"
fi
mkdir -p "$APP_DIR"

# 复制应用资产。不复制运行数据（venv/data/logs/instance/backups/Introduction 及
# static 下的上传目录），升级安装时这些目录原样保留、数据无损。
log "复制应用文件 → $APP_DIR"
tar -C "$REPO_ROOT" \
    --exclude='./static/uploads' --exclude='./static/homework' \
    --exclude='./static/submissions' --exclude='./static/chunks' \
    --exclude='./static/question_img' \
    --exclude='./tools/e2e_*.py' --exclude='./tools/review_*.py' \
    --exclude='./tools/ketcher-app' --exclude='./tools/__pycache__' \
    --exclude='./docs/*审查*.md' --exclude='./docs/*复审*.md' \
    --exclude='./docs/*评审*.md' --exclude='./docs/*评估*.md' \
    --exclude='__pycache__' --exclude='*.pyc' \
    -cf - \
    app static templates migrations frontend tools docs \
    entrypoint.py app.py LICENSE README.md requirements.txt \
    constraints.txt cdn_config.json builtin-it-tiku builtin-gaokao deploy \
    | tar -C "$APP_DIR" -xf -

# 运行期目录（含内置信息科技资源预置：1/ 目录内容放入 static/uploads，
# 与 Windows 安装包同口径）
for d in instance data logs backups static/uploads static/homework \
         static/submissions static/chunks static/question_img Introduction; do
    mkdir -p "$APP_DIR/$d"
done
if [ -d "$REPO_ROOT/1" ]; then
    cp -a "$REPO_ROOT"/1/. "$APP_DIR/static/uploads/"
fi

# ── 3. Python 虚拟环境与依赖 ───────────────────────────────
if [ ! -x "$APP_DIR/venv/bin/python" ]; then
    log "创建虚拟环境 ..."
    python3.11 -m venv "$APP_DIR/venv"
fi
log "安装 Python 依赖（按 constraints.txt 钉版本）..."
if [ -n "$PIP_INDEX" ]; then INDEX_ARGS=(-i "$PIP_INDEX"); else INDEX_ARGS=(); fi
"$APP_DIR/venv/bin/pip" install --upgrade pip >/dev/null
"$APP_DIR/venv/bin/pip" install "${INDEX_ARGS[@]}" \
    -r "$APP_DIR/requirements.txt" -c "$APP_DIR/constraints.txt"

# ── 4. 环境文件 /etc/itstudy/itstudy.env ───────────────────
log "写入环境文件 $ENV_FILE"
UPGRADE=0
[ -f "$ENV_FILE" ] && UPGRADE=1
if [ "$UPGRADE" -eq 0 ]; then
    umask 077
    {
        echo "# ITstudy 运行环境（systemd EnvironmentFile，root 读取后注入服务进程）"
        echo "# 优先级：环境变量 > postgresql.txt > 内置默认值"
        echo "DB_HOST=$DB_HOST"
        echo "DB_PORT=$DB_PORT"
        echo "DB_USER=$DB_USER"
        echo "DB_PASS=$DB_PASS"
        echo "DB_NAME=$DB_NAME"
        echo "PORT=8000"
        echo "TZ=Asia/Shanghai"
        echo "# 文件管理员账号固定到 instance 卷，升级/重装不丢"
        echo "ADMIN_ACCOUNT_FILE=$APP_DIR/instance/admin_account.txt"
        [ -n "$ADMIN_INIT_PASSWORD" ] && echo "ADMIN_INIT_PASSWORD=$ADMIN_INIT_PASSWORD"
    } > "$ENV_FILE"
    # 提示符中要求必填的口令；--db-pass 留空时先写占位，由部署者改文件
    if [ -z "$DB_PASS" ]; then
        warn "未提供 --db-pass：请编辑 $ENV_FILE 填写 DB_PASS 后重启服务"
        echo "DB_PASS=@@" >> "$ENV_FILE"
    fi
else
    log "检测到已有环境文件，保留数据库连接等既有配置（升级安装）"
    # 缺失的必需键补齐（PORT/TZ/ADMIN_ACCOUNT_FILE），不覆盖用户已改的 DB_*
    for kv in "PORT=8000" "TZ=Asia/Shanghai" "ADMIN_ACCOUNT_FILE=$APP_DIR/instance/admin_account.txt"; do
        key="${kv%%=*}"
        grep -q "^$key=" "$ENV_FILE" || echo "$kv" >> "$ENV_FILE"
    done
fi
chmod 600 "$ENV_FILE"

# ── 5. systemd 服务 ────────────────────────────────────────
install_unit() {  # install_unit <源文件> <目标名>
    if [ "$APP_DIR" != "/opt/itstudy" ]; then
        sed "s|/opt/itstudy|$APP_DIR|g" "$SCRIPT_DIR/$1" > "$UNIT_DIR/$2"
    else
        cp "$SCRIPT_DIR/$1" "$UNIT_DIR/$2"
    fi
}

if [ "$NO_SERVICE" -eq 0 ]; then
    # 升级/重装时先停服务（文件占用与连接收尾）
    if systemctl is-active --quiet itstudy 2>/dev/null; then
        log "停止旧服务 ..."
        systemctl stop itstudy
    fi
    install_unit itstudy.service itstudy.service
    if [ "$WITH_BACKUP_TIMER" -eq 1 ]; then
        install_unit itstudy-backup.service itstudy-backup.service
        install_unit itstudy-backup.timer itstudy-backup.timer
        systemctl enable --now itstudy-backup.timer
    fi
    systemctl daemon-reload
    systemctl enable itstudy.service
    systemctl restart itstudy.service
else
    warn "--no-service：已跳过 systemd 安装，可手动运行 $APP_DIR/venv/bin/python $APP_DIR/entrypoint.py"
fi

# ── 6. nginx 反向代理（可选） ──────────────────────────────
if [ "$WITH_NGINX" -eq 1 ]; then
    log "配置 nginx 反向代理 ..."
    mkdir -p "$NGINX_AVAILABLE" "$NGINX_ENABLED"
    # 代理密钥：与应用侧 PROXY_SECRET 同值（防内网直连伪造转发头）。
    # 环境文件已有则复用（升级安装保持一致），否则生成并写入两处。
    PROXY_SECRET="$(grep -m1 '^PROXY_SECRET=' "$ENV_FILE" 2>/dev/null | cut -d= -f2- || true)"
    if [ -z "$PROXY_SECRET" ]; then
        PROXY_SECRET="$(openssl rand -hex 32)"
        echo "PROXY_SECRET=$PROXY_SECRET" >> "$ENV_FILE"
        echo "TRUST_PROXY_HEADERS=1" >> "$ENV_FILE"
    fi
    sed -e "s|REPLACE_WITH_RANDOM_PROXY_SECRET|$PROXY_SECRET|" \
        -e "s|root /opt/itstudy;|root $APP_DIR;|" \
        -e "s|listen 80 default_server;|listen $LISTEN_PORT default_server;|" \
        -e "s|server_name _;|server_name $SERVER_NAME;|" \
        "$SCRIPT_DIR/nginx-itstudy.conf" > "$NGINX_AVAILABLE/itstudy.conf"
    ln -sf "$NGINX_AVAILABLE/itstudy.conf" "$NGINX_ENABLED/itstudy.conf"
    # 发行版默认站点与我们的 default_server 冲突，移除（升级时幂等）
    rm -f "$NGINX_ENABLED/default"
    nginx -t || die "nginx 配置校验失败：请检查 $NGINX_AVAILABLE/itstudy.conf"
    systemctl reload nginx || systemctl start nginx
    log "nginx 已启用：http://<服务器IP>/ （$LISTEN_PORT 端口 → 应用 8000）"
fi

# ── 7. 健康检查 ────────────────────────────────────────────
if [ "$NO_SERVICE" -eq 0 ]; then
    log "等待应用就绪（最多 120s，含数据库连接与建表迁移）..."
    ok=0
    for _ in $(seq 1 60); do
        if curl -fsS -o /dev/null http://127.0.0.1:8000/api/healthz 2>/dev/null; then
            ok=1; break
        fi
        sleep 2
    done
    if [ "$ok" -ne 1 ]; then
        warn "健康检查超时：查看 journalctl -u itstudy -n 50 与 $APP_DIR/logs/app.log"
    else
        log "应用已就绪 ✓"
    fi
fi

# ── 8. 安装完成提示 ────────────────────────────────────────
echo
log "安装完成。"
echo "  访问入口（未配 nginx 时直连应用端口）: http://<服务器IP>:8000"
[ "$WITH_NGINX" -eq 1 ] && echo "  访问入口（nginx 反代）            : http://<服务器IP>:$LISTEN_PORT"
echo "  服务管理                          : systemctl status|restart|stop itstudy"
echo "  运行日志                          : $APP_DIR/logs/app.log（或 journalctl -u itstudy）"
if [ "$UPGRADE" -eq 0 ]; then
    echo "  管理员初始密码                    : $APP_DIR/admin_account.initial.txt（首次登录成功后自动删除）"
fi
echo "  部署调优参数                      : $APP_DIR/instance/deploy.conf"
echo "  卸载                              : sudo bash $SCRIPT_DIR/uninstall.sh [--purge-data]"
echo "  完整文档                          : $APP_DIR/docs/Ubuntu裸机部署.md"
