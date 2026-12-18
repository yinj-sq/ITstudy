#!/usr/bin/env bash
# ============================================================
# ITstudy Ubuntu 裸机卸载脚本
#
# 用法：
#   sudo bash deploy/ubuntu/uninstall.sh              # 卸载程序，保留运行数据
#   sudo bash deploy/ubuntu/uninstall.sh --purge-data # 连同运行数据一起删除
#   sudo bash deploy/ubuntu/uninstall.sh --remove-user  # 同时删除 itstudy 系统用户
#
# 数据保留策略与 Windows 安装包一致：默认保留 instance（密钥/配置）、
# static 上传数据（uploads/homework/submissions/chunks/question_img）、
# data、logs，重装后数据无损；--purge-data 恢复出厂状态。
# ============================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="/opt/itstudy"
ENV_FILE="/etc/itstudy/itstudy.env"
SERVICE_USER="itstudy"
PURGE_DATA=0
REMOVE_USER=0

while [ $# -gt 0 ]; do
    case "$1" in
        --app-dir) APP_DIR="$2"; shift 2 ;;
        --purge-data) PURGE_DATA=1; shift ;;
        --remove-user) REMOVE_USER=1; shift ;;
        *) echo "[uninstall][错误] 未知参数: $1" >&2; exit 1 ;;
    esac
done

[ "$(id -u)" -eq 0 ] || { echo "[uninstall][错误] 需要 root 权限" >&2; exit 1; }

# ── 1. 停服务并移除 systemd 单元 ────────────────────────────
if command -v systemctl >/dev/null; then
    for unit in itstudy.service itstudy-backup.timer itstudy-backup.service; do
        if systemctl list-unit-files "$unit" >/dev/null 2>&1; then
            systemctl disable --now "$unit" >/dev/null 2>&1 || true
        fi
    done
    rm -f /etc/systemd/system/itstudy.service \
          /etc/systemd/system/itstudy-backup.service \
          /etc/systemd/system/itstudy-backup.timer
    systemctl daemon-reload
fi

# ── 2. 移除 nginx 站点 ──────────────────────────────────────
if [ -e /etc/nginx/sites-enabled/itstudy.conf ] || [ -e /etc/nginx/sites-available/itstudy.conf ]; then
    rm -f /etc/nginx/sites-enabled/itstudy.conf /etc/nginx/sites-available/itstudy.conf
    if command -v nginx >/dev/null && systemctl is-active --quiet nginx 2>/dev/null; then
        nginx -t >/dev/null 2>&1 && systemctl reload nginx || true
    fi
fi

# ── 3. 环境文件 ─────────────────────────────────────────────
rm -f "$ENV_FILE"
rmdir /etc/itstudy 2>/dev/null || true

# ── 4. 安装目录 ─────────────────────────────────────────────
if [ "$PURGE_DATA" -eq 1 ]; then
    echo "[uninstall] 删除安装目录（含运行数据）: $APP_DIR"
    rm -rf "$APP_DIR"
else
    echo "[uninstall] 保留安装目录与运行数据（重装后数据无损）: $APP_DIR"
    echo "            如需彻底清除请使用 --purge-data"
fi

# ── 5. 系统用户 ────────────────────────────────────────────
if [ "$REMOVE_USER" -eq 1 ] && id -u "$SERVICE_USER" >/dev/null 2>&1; then
    userdel "$SERVICE_USER"
    echo "[uninstall] 已删除系统用户 $SERVICE_USER"
fi

echo "[uninstall] 卸载完成。"
