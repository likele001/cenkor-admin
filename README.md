# Cenkor Admin · AI CMS

**开箱即用的 AI 内容管理系统**：AI 批量出稿 → 人工审校 → 多站点分发，
内置选题缺口分析、内容体检、落地页工坊、知识库 RAG。

底层是模块化企业后台底座（FastAPI + Vue 3 + 多租户 + RBAC），
ERP / MES / CRM 等以可装卸应用形式按需安装；核心平台可独立部署，**不依赖官网**。

> 生产部署（本机方案）：宝塔面板，见 [docs/baota_static_deploy.md](docs/baota_static_deploy.md)
> 一键试用（Docker）：`bash scripts/bootstrap-fullstack.sh`

| 项 | 值 |
|----|---|
| **类型** | 宿主机 + 宝塔托管（Docker Compose 为**可选交付路径**） |
| **服务** | 宝塔 Python 项目 + 宿主机 PostgreSQL 16 / Redis 7 / MinIO + 宝塔 nginx 静态 dist |
| **前端** | Vue 3 + Vite + Tailwind |
| **后端** | Python 3.11 + FastAPI + SQLAlchemy 2.0 async |

📖 **文档索引**：[`docs/index.md`](docs/index.md)
🧭 **数据库迁移规则（动迁移前必读）**：[`docs/migrations.md`](docs/migrations.md)
📦 **打包交付**：[`docs/packaging.md`](docs/packaging.md)
🤝 **参与贡献**：[`CONTRIBUTING.md`](CONTRIBUTING.md)

## 一键部署（Docker，可选）

> **本机生产不用 Docker**，走下面的「生产部署（宝塔面板）」。
> 这条 Docker 路径适合演示、交付试用、或在干净机器上快速验证全栈。
>
> 后端 + Celery + PostgreSQL + Redis + MinIO + 三个前端全部容器化，前端内置 Nginx。
> **不需要预先安装任何中间件**，一台装了 Docker 的干净机器即可。

**第 0 步 · 装 Docker**（机器上已有 `docker` + Compose v2 就跳过）：

```bash
curl -fsSL https://get.docker.com | sh
systemctl enable --now docker
docker compose version    # 确认能输出 v2.x
```

**第 1 步 · 一条命令部署**（含换源，二选一）：

```bash
git clone https://github.com/likele001/cenkor-admin.git
cd cenkor-admin

# 中国大陆 / WSL2：先换镜像源再构建（自动选阿里云 / 清华 / 腾讯云里可达的）
bash scripts/bootstrap-fullstack.sh --mirror cn

# 海外服务器 / GitHub Actions：用官方源（不加参数时脚本会实测吞吐自行判断）
bash scripts/bootstrap-fullstack.sh
```

> 直连 `pypi.org` 在国内约 30 kB/s，装依赖一步要 20 分钟以上；换源 + uv 并发下载后 1~2 分钟。
> **海外机器别加 `--mirror cn`**，国内镜像反而可能超时。
> 换源细节、可用镜像站与手工改法见 [`docs/fullstack_deploy.md`](docs/fullstack_deploy.md)。

脚本会自动完成全部步骤，中途无需干预：

1. 生成 `.env`（随机填充 `POSTGRES_PASSWORD` / `MINIO_ROOT_PASSWORD` / `SECRET_KEY`，权限 600）
2. `docker compose up -d --build` 拉起全部容器
3. 容器启动时自动执行数据库迁移并灌入种子数据（幂等）
4. 等待后端就绪，**在屏幕上打印访问地址和初始管理员口令**

部署完成后的地址（`<IP>` 为部署机 IP）：

| 地址 | 说明 |
|---|---|
| `http://<IP>:5185` | 管理后台 |
| `http://<IP>:5192` | 用户中心 |
| `http://<IP>:8001/api/docs` | API 文档 / Swagger |
| `http://<IP>:8001/api/health` | 健康检查 |

> ℹ️ **「应用中心」在开源仓库内** —— 管理后台自带（侧边栏「系统 → 应用中心」，
> `/system/apps`），可查看已装 App、安装 ZIP 包、启停应用，随 `bootstrap` 一起部署。
> **未开源的是「开发者门户」**（`frontend/developer-web/`，供开发者上架 App），
> 被 `.gitignore` 排除，默认不部署；源码齐全的机器上加 `--profile developer` 启用（端口 `5175`）。

管理员账号为 `admin@cenkor.cn`。**初始口令是随机生成的，只在首次启动时打印一次**
（`docker compose -f docker-compose.fullstack.yml logs backend | grep -A3 已创建管理员`），
请登录后立即修改。**忘了口令、或日志已被容器重建清空**时：

```bash
bash scripts/reset-admin-password.sh                        # 随机生成新口令并打印
bash scripts/reset-admin-password.sh --password '你的新口令'  # 或指定口令
```

> ⚠️ 本仓库**没有任何默认口令**，`admin123` 之类的「常见默认密码」一律无效
> （它是本仓库历史上真实泄露过、现已移除的口令，别再用）。

> 端口全部可用 `.env` 里的 `FS_*` 变量覆盖。完整说明见
> [`docs/fullstack_deploy.md`](docs/fullstack_deploy.md)。

## 快速启动（开发）

> ⛔ **不要在服务器上执行本节。** 这里跑的是开发编排（`docker-compose.yml`）：
> 前端是 Vite dev server、后端是 `uvicorn --reload`，并且会**额外启动一个 nginx 容器抢占宿主机 80/443**。
> 服务器上已有宝塔 / 系统 nginx 时，必然报 `failed to bind host port 0.0.0.0:80`。
> 部署到服务器请用上面的「一键部署（Docker，推荐）」或下面的「生产部署（核心）」。
>
> 怎么判断自己跑错了：容器名是 `cenkor-nginx` / `cenkor-admin-web` 就说明是开发编排；
> 正确的全栈容器名一律以 `cenkorfs-` 开头。

仅用于**本地开发机**：

```bash
cp .env.example .env
docker compose -f docker-compose.yml up -d   # 显式指定文件，避免误跑成部署
```

> 开发机的 80/443 也被占用时（比如本地装了 nginx）：
> `HTTP_PORT=8080 HTTPS_PORT=8443 docker compose -f docker-compose.yml up -d`。

- 管理后台：http://localhost:5173
- 用户中心：http://localhost:5175（`npm run dev:portal`）
- API：http://localhost:8002/api/docs
- 管理员账号：`admin@cenkor.cn`（**初始口令随机生成，不写死在源码与文档里**）

> 后端启动时 lifespan 会自动执行 `alembic upgrade heads` 建表，**无需手动跑迁移**（迁移图含公开链与商业应用闭源链，统一用 `heads` 升级）。
> 种子数据经 `docker compose exec backend python -m cenkor_admin.scripts.seed` 生成；
> 未设置环境变量 `CENKOR_ADMIN_PASSWORD` 时会生成随机口令并**只打印一次**。

> ⚠️ **安全提示（务必阅读）**
>
> 本仓库**不包含任何默认口令**，每个实例的管理员口令都在首次初始化时随机生成。
> **部署到公网之前，必须先做两件事：**
> 1. 用随机生成的初始口令登录，并立即在后台改成自己的口令
> 2. 确认 `.env` 里的 `SECRET_KEY` 是随机值（不要用 `.env.example` 里的占位值）
>
> 这两步在 `bash scripts/bootstrap-fullstack.sh` 部署流程里已自动完成。

## 生产部署（宝塔面板）

> **本机生产就是这条路径：宿主机 + 宝塔，不使用 Docker。**
> 从零开始的逐步操作（含每个 `.env` 变量怎么填）见
> **[docs/baota_static_deploy.md](docs/baota_static_deploy.md)**。

| 组件 | 位置 | 端口 |
|---|---|---|
| 后端 FastAPI | 宝塔 Python 项目 `cenkor`（用户 `www`） | `127.0.0.1:8002` |
| PostgreSQL 16 | 面板软件商店安装 | `127.0.0.1:5432` |
| Redis 7 | 面板软件商店安装（`requirepass`） | `127.0.0.1:6379` |
| MinIO | 宿主机二进制 + systemd | `127.0.0.1:9000` |
| 前端 | 宝塔 Nginx 直接 serve `frontend/admin-web/dist` | 80 / 443 |

### 部署 8 步

**第 1 步 · 面板装软件**：软件商店安装 Nginx、PostgreSQL 16、Redis 7、Node 20/22；
MinIO 商店里没有，用二进制 + systemd 装（完整命令见
[部署文档 §7 · MinIO 宿主机安装](docs/baota_static_deploy.md#七minio宿主机安装启动与建桶)）；
pgvector 源码编译（可选，AI 语义检索用）。

**第 2 步 · 拉代码 + Python 环境 + 装依赖**：

```bash
cd /www/wwwroot
git clone <你的仓库地址> admin
cd admin
# 宝塔 → Python 项目 → 环境管理，创建 3.11/3.12 环境 cenkor
# 环境路径：/www/server/pyporject_evn/cenkor

export VENV=/www/server/pyporject_evn/cenkor
cd backend
$VENV/bin/pip install -r requirements.txt
```

**第 3 步 · 复制并修改 `backend/.env`**（先复制模板，再改 Docker 默认值）：

```bash
cd /www/wwwroot/admin/backend
cp -n .env.example .env          # 先复制，别跳过
```

模板里的端口和密码是 Docker 版（`5433 / 6380 / 9002`、`change-me`），直接启动连不上。
按 [部署文档 §4.2](docs/baota_static_deploy.md) 的命令一次性改成本机端口 + 随机密码，
再按 §4.3 补上 `APP_ENV=production` / `DEBUG=false`。
不想手工改也可以：`cd .. && ADMIN_DOMAIN=... PORTAL_DOMAIN=... bash scripts/gen-panel-env.sh --force`。

**`.env` 必须放在 `backend/.env`，权限 600、属主 `www`。**
另外确认 `S3_ENDPOINT` 是浏览器可访问的地址（公网 IP:9000 或 MinIO 子域），不要只写 `127.0.0.1`。

**第 4 步 · 建库**（密码直接用 `.env` 里的，保证三边一致）：

```bash
cd /www/wwwroot/admin/backend
PG_PW=$(grep -E '^POSTGRES_PASSWORD=' .env | cut -d= -f2-)

/www/server/pgsql/bin/psql -U postgres -d postgres <<SQL
CREATE USER cenkor WITH PASSWORD '$PG_PW';
CREATE DATABASE cenkor OWNER cenkor ENCODING 'UTF8' TEMPLATE template0;
\c cenkor
GRANT ALL ON SCHEMA public TO cenkor;
SQL
```

**第 5 步 · Redis 设密码**：从 `.env` 的 `REDIS_URL` 取出密码，面板 → Redis → 配置修改，
加 `requirepass 同一个密码`，重载。库号与 `.env` 的 `REDIS_URL` 保持一致（默认 db5）。

**第 6 步 · MinIO 账号**：把 `.env` 里的 `S3_ACCESS_KEY` / `S3_SECRET_KEY` 写进
`/etc/default/minio` 的 `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD`，重启 minio；
用 `mc` 建 `cenkor-public` / `cenkor-private` 两个桶，公开桶设匿名读。

**第 7 步 · 迁移、初始化管理员**：

```bash
export VENV=/www/server/pyporject_evn/cenkor
cd /www/wwwroot/admin/backend

$VENV/bin/alembic upgrade heads

PYTHONPATH=src $VENV/bin/python3 -m cenkor_admin.scripts.seed
# 打印一次管理员 admin@cenkor.cn 的随机初始口令
```

**第 8 步 · 添加 Python 项目 + 构建前端 + 建站**：

| 字段 | 值 |
|---|---|
| 项目名称 | `cenkor` |
| 项目路径 / 运行目录 | `/www/wwwroot/admin/backend` |
| 启动方式 | 命令行启动 |
| 启动命令 | `/www/server/pyporject_evn/cenkor/bin/python3 -m uvicorn cenkor_admin.main:app --host 127.0.0.1 --port 8002 --app-dir /www/wwwroot/admin/backend/src` |
| 环境变量 | 从文件加载 → `/www/wwwroot/admin/backend/.env` |
| 启动用户 | `www` |
| 安装依赖包 | `backend/requirements.txt` |

> **不要加 `--workers`**：启动时会跑数据库迁移，多 worker 会并发迁移。

```bash
cd /www/wwwroot/admin
npm ci                          # 仓库根装一次（npm workspaces）
bash scripts/build-frontends.sh # 产物：frontend/admin-web/dist
```

宝塔新建站点 → 根目录指向 `frontend/admin-web/dist` → 纯静态；
伪静态用 `deploy/baota/rewrite-admin.conf`；`/api/` 反代到 `127.0.0.1:8002`；
最后申请 Let's Encrypt 证书并强制 HTTPS。

📖 **每一步的字段、SQL、报错处理、验收清单 → [docs/baota_static_deploy.md](docs/baota_static_deploy.md)**
📖 **本机端口台账 / 配置优先级 / 回滚 → [docs/deploy.md](docs/deploy.md)**

> 🔴 **前端依赖必须在仓库根执行 `npm ci`，不要进 `frontend/*/` 里单独装。**
> 原因与故障排查见文档中心「[二次开发指南 → 前端依赖安装与构建故障排查](https://admin.cenkor.cn/landing/docs/dev_guide)」。

其他部署模式（交付 / 换环境时用）：

| 模式 | 命令 | 文档 |
|------|------|------|
| Docker 全栈（演示 / 交付） | `bash scripts/bootstrap-fullstack.sh` | [`docs/fullstack_deploy.md`](docs/fullstack_deploy.md) |
| 宝塔静态 dist + Docker 中间件 | `bash scripts/deploy.sh --mode baota-static` | [`docs/baota_static_deploy.md`](docs/baota_static_deploy.md) |
| 裸机 systemd | `sudo bash scripts/install-native.sh` | [`docs/native_deploy.md`](docs/native_deploy.md) |

> Docker 全栈首次启动会自动生成 `.env`（随机密钥）→ 迁移建表 → 灌种子数据 → 打印初始口令。
> 地址：管理后台 `http://<IP>:5185`、用户中心 `http://<IP>:5192`、API `http://<IP>:8001/api/docs`。

## 模块

- **admin-web** — CMS / RBAC / 应用中心 / 审计
- **portal-web** — 商店前台（注册 / 登录 / 资料）。**私有资产，不在本仓库**，
  源码用 `.gitignore` 排除；开源版直接用官方商店。
- **backend** — FastAPI + Celery + 公开 CMS API（`/api/v1/public/*`）

## 打包交付

```bash
bash scripts/package-core.sh    # → release/cenkor-admin-core-*.tar.gz
```

详见 [`docs/packaging.md`](docs/packaging.md)、[`docs/release/`](docs/release/)。

## 可选扩展

- 外部官网 CMS：[`docs/addons/website_cms.md`](docs/addons/website_cms.md) · [`deploy/addons/`](deploy/addons/)

## 数据库

- **PostgreSQL 16**（生产与 CI 均以此为准）
- 不支持 MySQL：迁移链与 app schema 依赖 `JSONB`、`CREATE OR REPLACE VIEW`、
  `to_regclass()`、`TIMESTAMPTZ`、`TEXT[]` 等 PostgreSQL 专有特性
- `core/compat.py` 保留了 `json_column` / `alembic_json` / `order_nulls_last`
  跨库兼容层（25 处迁移在用），但迁移链中仍有直接写死的 `JSONB`，
  MySQL 路径未完成，不可用于生产

## 备份

```bash
bash scripts/backup.sh
```

## 开源许可

本项目基于 [MIT License](LICENSE) 开源，版权归 **李可乐** 所有（© 2026）。

你可以自由地使用、复制、修改、合并、发布、分发、再许可及销售本软件，
**包括用于商业目的**，唯一条件是保留上述版权声明与许可声明。

### 适用范围

本许可仅覆盖**本仓库内 git 跟踪的内容**（`backend/`、`frontend/`、`scripts/`、文档等）。

**支付中心与应用交易层已开源**（v0.5.11 起）：`apps/payment`（支付宝 / 微信 /
虎皮椒三通道 + 收银台 + 订单）与 `apps/commerce`（定价 / 订单 / 授权 / 云端安装）
随平台同 MIT 授权，可自由用于商业项目，**不单独收费、也不需要授权码**。

以下模块**不在本仓库内，不适用本许可**，需单独授权：

- 商业应用：ERP / CRM / MES / 工作流（`apps/erp`、`apps/crm`、`apps/mes`、`apps/workflow`）
- 内容采集（`apps/collect`，源码在外置目录 `backend/src/apps/collect/`）
- 开发者门户（`frontend/developer-web`）

如果你拿到的是「开源内核 + 商业应用」的混合部署，请不要把根目录的 `LICENSE`
理解为对全部目录的授权。

本软件按「原样」提供，不作任何明示或暗示的担保，详见 [LICENSE](LICENSE)。