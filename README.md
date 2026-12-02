# Cenkor Admin · AI CMS

**开箱即用的 AI 内容管理系统**：AI 批量出稿 → 人工审校 → 多站点分发，
内置选题缺口分析、内容体检、落地页工坊、知识库 RAG。

底层是模块化企业后台底座（FastAPI + Vue 3 + 多租户 + RBAC），
ERP / MES / CRM 等以可装卸应用形式按需安装；核心平台可独立部署，**不依赖官网**。

> 一分钟部署：`bash scripts/bootstrap-fullstack.sh`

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

## 一键部署（Docker，推荐）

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

## 生产部署（核心）

> 部署到公网前，请先完成上文「安全提示」中的三件事（改默认密码、换 `SECRET_KEY`、
> 清理种子账号），并确认 `.env` 未被提交进版本库。

**本机生产环境是「宿主机 + 宝塔」，不使用 Docker：**

| 组件 | 位置 | 端口 |
|---|---|---|
| 后端 FastAPI | 宝塔 Python 项目 `cenkor`（用户 `www`） | `8002` |
| PostgreSQL | 宿主机原生 | `5432` |
| Redis | 宿主机原生 | `6379` / `db5` |
| MinIO | 宿主机原生（systemd） | `9000` |
| 前端 | 宝塔 nginx 直接 serve `frontend/*/dist` | — |

📖 **完整流程 / 端口台账 / 配置优先级 / 验证清单 / 回滚与排障 → [`docs/deploy.md`](docs/deploy.md)**

```bash
# 前端依赖在【仓库根】装一次（npm workspaces，锁文件只有根目录的 package-lock.json）
npm ci                             # 不要在 frontend/*/ 里单独 npm install
bash scripts/build-frontends.sh    # 构建前端 dist（宝塔直接 serve，构建完即生效）
# 后端改动后：在宝塔面板 → 网站 → Python 项目 → cenkor → 重启
```

> 🔴 **依赖安装必须在仓库根执行 `npm ci`。** 根 `package.json` 声明了
> `workspaces: ["frontend/*"]`，所有前端依赖统一提升到根 `node_modules`，
> 子目录里没有、也不应该有各自的 lockfile。在 `frontend/*/` 里跑 `npm install`
> 会另建一套 node_modules 与根的那套冲突，症状是「装过了却报模块找不到」。
> 细节见 [`docs/dev_guide.md`](docs/dev_guide.md) 的「前端依赖安装与构建故障排查」。

**可选部署模式**（交付给别人 / 换环境，本机未采用）：

```bash
bash scripts/bootstrap-fullstack.sh     # 见上方「一键部署（Docker）」
```

- 后端 API：http://服务器IP:8001/api/health → `/api/docs`
- 管理后台：http://服务器IP:5185
- 门户：http://服务器IP:5192
- 开发者门户：http://服务器IP:5175（可选，需 `--profile developer` 且源码齐全）

> 首次部署自动完成：生成 `.env`（随机密钥）→ 数据库迁移建表 → 灌入种子数据 → 打印访问地址与初始口令。
> 以上全部由容器入口脚本 `docker/fullstack/entrypoint.sh` 完成，**不再需要手动 `exec` 两条命令**。
> 完整说明见 [`docs/fullstack_deploy.md`](docs/fullstack_deploy.md)。

其他部署模式：

| 模式 | 命令 | 文档 |
|------|------|------|
| Docker 全栈（交付演示） | `bash scripts/deploy.sh --mode docker` | [`docs/fullstack_deploy.md`](docs/fullstack_deploy.md) |
| 宝塔静态 dist + Docker 中间件 | `bash scripts/deploy.sh --mode baota-static` | [`docs/baota_static_deploy.md`](docs/baota_static_deploy.md) |
| 裸机 systemd | `sudo bash scripts/install-native.sh` | [`docs/native_deploy.md`](docs/native_deploy.md) |

```bash
bash scripts/gen-secrets.sh          # 通用域名占位符
bash scripts/deploy-baota-static.sh    # 构建 dist + 起后端
```

## 模块

- **admin-web** — CMS / RBAC / 应用中心 / 审计
- **portal-web** — 注册 / 登录 / 资料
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