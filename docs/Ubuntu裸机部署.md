# Ubuntu 裸机部署指南（ITstudy v6.3.1+）

> 本文面向**不在 Docker 里跑**、直接在 Ubuntu 服务器上部署 ITstudy 的场景。
> 与之并列的还有 [容器部署指南](容器部署.md)（Docker / compose）；两条路线功能等价、
> 数据互不相通，按机房/服务器条件二选一。

## 一、部署形态总览

| 形态 | 安装方式 | 适合场景 |
|------|----------|----------|
| **裸机（本文）** | `.run` 自解压安装包，或 `deploy/ubuntu/install.sh` 在线脚本 | 单机服务器、机房离线部署、不想装 Docker |
| 容器 | `docker compose up -d`（见[容器部署指南](容器部署.md)） | 已有 Docker 环境、要多实例/易迁移 |

裸机形态的运行结构：

```
浏览器 → nginx(80, 可选) → Waitress(127.0.0.1:8000, systemd 托管)
                                  ↓
                       PostgreSQL(本机或远程)
```

- 服务以专用系统用户 `itstudy`（nologin）运行，`systemd` 托管，开机自启
- 配置在 `/etc/itstudy/itstudy.env`（数据库连接、端口、代理密钥等）
- 调优参数在 `/opt/itstudy/instance/deploy.conf`（线程数、限流、缓存等）
- 数据全部在 `/opt/itstudy` 下（`instance` 密钥/配置、`static/uploads` 等上传
  目录、`data`、`logs`），升级/重装不动这些目录即数据无损

## 二、系统要求

| 项 | 要求 |
|----|------|
| 系统 | Ubuntu 22.04 / 24.04 x86_64（24.04 需启用 universe 源） |
| Python | 3.11（安装器自动装 `python3.11` + `python3.11-venv`，与 Windows/Docker 两通道一致） |
| PostgreSQL | 14+（本机新装走发行版源：22.04→PG14、24.04→PG16；远程可连任意版本） |
| 内存 | 建议 ≥ 4 GB（Waitress 默认 48 线程，可按 `deploy.conf` 调低） |
| 磁盘 | 应用+内置资源约 1 GB，上传文件按使用量另计 |
| 网络 | 离线安装依赖 `wheels-linux/`（随包）；在线安装访问 PyPI 镜像 |

> **时区注意**：签到窗口、课表节次、自动切班、作业截止全部按**服务器本地时间**
> 判定。安装器已写入 `TZ=Asia/Shanghai` 并安装 tzdata；服务器若不在东八区使用，
> 请同步修改 `/etc/itstudy/itstudy.env` 的 `TZ`。

## 三、方式一：.run 安装包（推荐，支持离线）

### 3.1 安装

```bash
# 上传 ITstudy-v6.3.1-Setup-Ubuntu-x64.run 到服务器后：
sudo bash ITstudy-v6.3.1-Setup-Ubuntu-x64.run
```

安装向导按顺序询问：

1. **授权许可**（同意后继续）
2. **安装目录**（默认 `/opt/itstudy`）
3. **数据库**（三选一）：
   - `1` 连接已有 PostgreSQL——依次输入地址/端口/用户/密码/库名，安装时自动验证连接（失败可重试 3 次）
   - `2` 本机新装 PostgreSQL——自动安装发行版 PG、创建数据库与账号（**必须设置强密码**）
   - `3` 跳过——稍后手动编辑 `/etc/itstudy/itstudy.env`
4. **管理员初始密码**（留空则随机生成，装完在 `admin_account.initial.txt` 查看）
5. **nginx 反向代理**（推荐开启；询问对外域名/IP 与监听端口，默认 80）
6. **每日定时备份**（可选，systemd timer 每日 02:30 跑 `tools/scheduled_backup.py`）

安装完成后输出访问入口与后续操作提示；重复运行同一个 `.run` 即**升级安装**
（自动停旧服务、覆盖代码、重装依赖、保留全部运行数据）。

> 离线机房：安装包自带 `wheels-linux/`（cp311，按 `constraints.txt` 钉版本），
> 依赖安装走 `--no-index`；离线包缺失时自动回退在线镜像（清华 → 官方 PyPI）。

### 3.2 验证

```bash
systemctl status itstudy            # active (running)
curl http://127.0.0.1:8000/api/healthz   # 返回 200
# 首次登录密码（全新安装）：
sudo cat /opt/itstudy/admin_account.initial.txt
```

浏览器访问 `http://<服务器IP>:8000`（未配 nginx）或 `http://<服务器IP>`（已配 nginx）。

### 3.3 卸载

```bash
sudo bash ITstudy-v6.3.1-Setup-Ubuntu-x64.run --uninstall
# 交互确认：是否删除运行数据（默认保留，重装数据无损）、是否删除系统用户
```

## 四、方式二：在线脚本（开发者/CI 部署）

在仓库根目录（或任何有源码的机器）：

```bash
sudo bash deploy/ubuntu/install.sh \
    --db-host 127.0.0.1 --db-user postgres --db-pass 强口令 --db-name itstudy \
    --with-nginx --with-backup-timer
```

| 参数 | 说明 |
|------|------|
| `--db-host/--db-port/--db-user/--db-pass/--db-name` | 数据库连接（写入 env 文件） |
| `--admin-init-password` | 预置管理员初始密码 |
| `--with-nginx` `--server-name` `--listen-port` | nginx 反代及域名/端口 |
| `--with-backup-timer` | 每日定时备份 |
| `--pip-index URL` | pip 镜像（默认清华，留空用官方） |
| `--app-dir` / `--no-service` | 自定义安装目录 / 只装文件不装服务 |

重复执行即升级（保留数据）。卸载：

```bash
sudo bash deploy/ubuntu/uninstall.sh            # 保留运行数据
sudo bash deploy/ubuntu/uninstall.sh --purge-data --remove-user
```

## 五、nginx 反向代理说明

配置在 `/etc/nginx/sites-available/itstudy.conf`（由安装器从
`deploy/ubuntu/nginx-itstudy.conf` 生成）。要点：

- **私有上传目录**（`/static/submissions|homework|chunks|uploads/`）一律代理回应用
  做鉴权，**不要**改成 nginx 直服——否则学生数据可被匿名枚举下载
- `gzip_static on` 依赖预压缩副本：升级后如手工改动过 `static` 下大文件，
  执行 `sudo -u itstudy /opt/itstudy/venv/bin/python /opt/itstudy/tools/precompress_static.py --refresh-only`
  （安装包构建时已校准；`.gz` 存在时 nginx 原样下发，源文件改了不重跑会拿到旧脚本）
- Ubuntu 的 nginx-core 自带 `gzip_static` 模块；可用
  `nginx -V 2>&1 | grep gzip_static` 确认，缺失时装 `nginx-full`
- 代理密钥：安装器自动生成随机 `PROXY_SECRET` 写入 env 文件与 nginx 配置两处
  （防内网直连应用端口伪造转发头）。手工部署时用 `openssl rand -hex 32` 生成并同步两处

## 六、PostgreSQL 与备份

- **本机新装**（向导选项 2）：发行版 PG（22.04→14 / 24.04→16），服务名
  `postgresql`，角色/库由向导创建；`pg_dump` 客户端与服务端同版本，备份无忧
- **远程数据库**：`pg_dump` 客户端主版本**必须 ≥ 服务端主版本**（pg_dump 拒绝对
  更新版本的服务端执行，管理端备份页会报错）。缺客户端时装
  `apt-get install postgresql-client`；版本不足时按
  [postgresql-guide.md](postgresql-guide.md) 添加 PGDG 源装新版客户端
- **定时备份**：安装向导可选启用 systemd timer（每日 02:30，`backups/scheduled/`，
  保留 30 天）。手动执行：`systemctl start itstudy-backup`。加密备份：在 env 文件
  追加 `ITSTUDY_BACKUP_PASSWORD=口令`

## 七、升级与回滚

- **升级**：直接运行新版本 `.run`（或重跑 `install.sh`）。流程：停服务 → 覆盖代码
  → 重装依赖（按新 constraints）→ 重启。`instance/`（密钥、deploy.conf）、
  `static` 上传数据、`data/`、`logs/` 原样保留
- **回滚**：用旧版本 `.run` 重复以上流程即可（数据库结构变更一般向前兼容；
  涉及迁移回退的特殊情况见[系统部署手册](系统部署手册.md)）
- 升级后**必须重跑预压缩**（若 `.run` 构建前已校准则无需）：见第五节

## 八、常见问题排查

| 症状 | 排查 |
|------|------|
| 服务起不来 | `journalctl -u itstudy -n 50`；`/opt/itstudy/logs/app.log`；`systemctl restart itstudy` 观察 |
| 健康检查超时 | 通常是数据库连不上：检查 `/etc/itstudy/itstudy.env` 的 DB_*、`pg_isready`、远程 PG 的 pg_hba.conf 是否放行本机 |
| 页面时间偏 8 小时 | `TZ` 未生效：确认 `tzdata` 已装、env 文件有 `TZ=Asia/Shanghai`、`systemctl daemon-reload && restart itstudy` |
| nginx 502 | 应用没起来（见上）；或端口不对：裸机默认 8000（Windows 版是 5000），确认 nginx `proxy_pass` 为 8000 |
| 上传大文件 413 | nginx `client_max_body_size` 低于应用上限：配置里已按 210m 对齐，勿改小 |
| 备份失败 | `pg_dump` 客户端版本低于服务端（见第六节）；或 `pg_dump` 不在 PATH（`which pg_dump`） |
| 端口冲突 | 改 nginx `listen` 与 `server_name`（`/etc/nginx/sites-available/itstudy.conf`）；应用端口改 env 文件 `PORT` 并同步 nginx `proxy_pass` |

## 九、与容器部署的差异

| 项 | 裸机 | 容器 |
|----|------|------|
| 服务托管 | systemd（`itstudy` 用户） | Docker（UID 10001 非 root） |
| 数据库 | 本机 apt 或远程 | compose 内置 postgres:16 容器 |
| 端口 | 8000（应用）/ 80（nginx） | 8000（映射 `APP_PORT`） |
| 升级 | 重跑 `.run`/`install.sh` | `docker compose up -d --build` |
| 卸载 | `--uninstall`（数据可选保留） | `docker compose down -v`（注意卷删除） |

两种形态的**应用行为完全一致**（同一套代码、同一组钉死依赖、同样以非 root
运行）；切换形态需要自行迁移数据库与上传文件。
