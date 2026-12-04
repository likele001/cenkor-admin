# Cenkor Admin · 宝塔面板部署指南

> **适用场景**：后端 FastAPI + 前端 Vue 3 SPA，全部跑在**一台宿主机**上，用**宝塔面板**托管。
> **本机生产就是这个方案**：不使用 Docker，中间件（PostgreSQL / Redis / MinIO）都是宿主机原生服务。
>
> Docker 全栈部署是**可选交付路径**，见 [`fullstack_deploy.md`](fullstack_deploy.md)；
> 裸机 systemd 见 [`native_deploy.md`](native_deploy.md)。
>
> 本文按「**从一台干净服务器开始，一步一步照着做**」编写。命令里的域名、密码请换成你自己的。

---

## 目录

1. [部署总览（先看这里）](#一部署总览先看这里)
2. [宝塔软件商店：装齐依赖](#二宝塔软件商店装齐依赖)
3. [拉代码与 Python 环境](#三拉代码与-python-环境)
4. [生成并填写 backend/.env（重点）](#四生成并填写-backendenv重点)
5. [PostgreSQL：建库与建用户](#五postgresql建库与建用户)
6. [Redis：设置密码](#六redis设置密码)
7. [MinIO：宿主机安装、启动与建桶](#七minio宿主机安装启动与建桶)
8. [数据库迁移与管理员初始化](#八数据库迁移与管理员初始化)
9. [宝塔添加 Python 项目](#九宝塔添加-python-项目)
10. [Celery 进程守护（可选）](#十celery-进程守护可选)
11. [构建前端 dist](#十一构建前端-dist)
12. [宝塔建站：静态站点 + API 反代 + SSL](#十二宝塔建站静态站点--api-反代--ssl)
13. [验收清单](#十三验收清单)
14. [日常发布与运维](#十四日常发布与运维)
15. [常见问题](#十五常见问题)
16. [附录 A：完整 .env 参考](#附录-a完整-env-参考)
17. [附录 B：端口与路径速查](#附录-b端口与路径速查)
18. [附录 C：面板「添加 Python 项目」填写表](#附录-c面板添加-python-项目填写表)

---

## 一、部署总览（先看这里）

### 1.1 架构

```
                    ┌──────────────────────────────────────┐
                    │          宝塔 Nginx（80 / 443）        │
                    └──────────────────────────────────────┘
                       │                              │
                admin.cenkor.cn                portal.cenkor.cn（可选）
              根目录 = admin-web/dist          根目录 = portal-web/dist
                    │  /api/ 反代                   │  /api/ 反代
                    └──────────────┬───────────────┘
                                   ▼
                     127.0.0.1:8002  FastAPI（宝塔 Python 项目）
                                   │
              ┌────────────────────┼────────────────────┐
              ▼                    ▼                    ▼
        PostgreSQL 16          Redis 7              MinIO
        127.0.0.1:5432        127.0.0.1:6379       127.0.0.1:9000
```

### 1.2 端口与域名规划

| 用途 | 域名示例 | 宝塔类型 | 根目录 / 去向 |
|---|---|---|---|
| 管理后台 | `admin.cenkor.cn` | 纯静态 | `frontend/admin-web/dist` |
| 用户中心（可选） | `portal.cenkor.cn` | 纯静态 | `frontend/portal-web/dist` |
| API（可不单独建站） | — | 由静态站 `/api/` 反代 | `127.0.0.1:8002` |

| 服务 | 端口 | 监听地址 | 说明 |
|---|---|---|---|
| FastAPI | **8002** | `127.0.0.1` | 只给 Nginx 反代 |
| PostgreSQL | **5432** | `127.0.0.1` | 面板安装 |
| Redis | **6379** | `127.0.0.1` | 面板安装，必须设密码 |
| MinIO API | **9000** | 见 §7 | 对象存储 |
| MinIO 控制台 | **9001** | `127.0.0.1` | 仅本机看，可不开放 |

### 1.3 要准备的 4 个密码

| 密码 | 用途 | 生成命令 |
|---|---|---|
| PostgreSQL | 数据库用户 `cenkor` | `openssl rand -base64 48 \| tr -dc 'A-Za-z0-9' \| cut -c1-28` |
| Redis | `requirepass` | 同上，取 24 位 |
| MinIO | `MINIO_ROOT_PASSWORD` | 同上，取 28 位 |
| `SECRET_KEY` | JWT 签名 | `openssl rand -hex 32` |

> **不要自己编密码，也不要用 `admin123`、`cenkor123` 这类。**
> §4.2 会一次性随机生成这 4 个密码并写进 `backend/.env`，同时打印出来给你备份。

### 1.4 三条铁律（最容易配错）

1. 前端站点根目录必须是 **`dist`**，类型选 **纯静态**，**关闭 PHP**；
2. **只**把 `/api/` 反代到 `127.0.0.1:8002`，**不要**整站 `location /` 反代后端；
3. 伪静态用 `if + rewrite` 做 SPA 回退，**不要**在伪静态里写 `location /`（会和主配置冲突）。

---

## 二、宝塔软件商店：装齐依赖

### 2.1 安装清单

面板左侧 **软件商店**，逐个安装。装完点「设置」，确认**服务已启动**、**开机自启**。

| 软件 | 版本 | 商店位置 | 装完确认 |
|---|---|---|---|
| Nginx | 1.22+ | 运行环境 | 首页显示运行中 |
| PostgreSQL | **16** | 运行环境 / 数据库 | `5432` 在监听 |
| Redis | **7** | 运行环境 | `6379` 在监听 |
| Node 版本管理器 | — | 软件商店 | 能切到 Node 20 或 22 |
| Python 项目管理器 | 面板内置 | 网站 → Python 项目 | 能新建环境 |
| 进程守护管理器（Supervisor） | — | 软件商店 | Celery 用，可选 |
| Git | 任意 | 软件商店 / 系统包 | `git --version` 有输出 |

> MinIO 商店没有官方件，用二进制 + systemd 装，完整命令见 §7（下载 → 建用户 → 写账号 → systemd → 建桶）。
> pgvector 要源码编译，见 §2.3。

### 2.2 确认 Python 与 Node

```bash
# Python：项目要求 3.11+，建议 3.11 / 3.12（不要选 3.14，部分依赖还没轮子）
/www/server/pyporject_evn/cenkor/bin/python3 -V 2>/dev/null || echo "环境尚未创建，见 §3.2"

# Node：20 或 22
node -v
npm -v
```

### 2.3 安装 pgvector（可选，但推荐）

AI 语义检索需要 `vector` 扩展。面板不带，在 **终端** 编译：

```bash
# Debian / Ubuntu
apt install -y build-essential git
# CentOS / Alma / Rocky
# yum install -y gcc gcc-c++ make git

git clone --branch v0.8.0 --depth 1 https://github.com/pgvector/pgvector.git
cd pgvector
make
make install PG_CONFIG=/www/server/pgsql/bin/pg_config
cd .. && rm -rf pgvector
```

装完先别急着建扩展——等 §5.2 建完库，再到 §5.5 执行 `CREATE EXTENSION vector`。

> 没装也能启动后端，只是 AI 语义检索不可用；后补时装完扩展，重启 Python 项目即可。

---

## 三、拉代码与 Python 环境

### 3.1 拉代码

```bash
cd /www/wwwroot
git clone <你的仓库地址> admin
cd admin
```

> 目录名用 `admin` 只是本文约定（新服务器就是 `/www/wwwroot/admin`）；
> 已有目录就 `cd /www/wwwroot/admin && git pull`。

### 3.2 创建 Python 虚拟环境

**必须是「虚拟环境」，不要选系统级环境。**

网站 → **Python 项目 → 环境管理 → 添加环境**：

| 字段 | 值 |
|---|---|
| 环境名称 | `cenkor`（和面板里显示的一致即可） |
| Python 版本 | **3.11 或 3.12** |
| 环境类型 | **虚拟环境** |

> ⚠️ 如果你面板里的 `cenkor` 显示为「虚拟环境 · Python **3.15.0**」：不要直接用。
> 项目虽然只要求 `>=3.11`，但实测 SQLAlchemy 2.0.36 在 3.15 下 import 就直接
> `TypeError: descriptor '__getitem__' requires a 'typing.Union' object`；
> asyncpg、psycopg2-binary、pydantic-core、bcrypt 等依赖也常缺 cp315 预编译 wheel，
> `pip install` 会现场编译，极易失败。
> **请在环境管理里把它重建成 3.11 / 3.12**，或新建 `cenkor312` 并同步替换下文路径。
>
> 系统级 `Python 3.10.12` 低于项目最低版本要求（3.11），也不能选。
> 确实只能用 3.15 时，至少把 SQLAlchemy 升到 2.1+：`pip install -U 'sqlalchemy[asyncio]'`。

创建后路径以面板显示为准，通常是 `/www/server/pyporject_evn/cenkor`（宝塔目录名拼写就是 `pyporject_evn`）。

**方式二：已有环境时确认**

```bash
# 路径按面板里实际显示的改
/www/server/pyporject_evn/cenkor/bin/python3 -V
# 期望 Python 3.11.x 或 3.12.x；显示 3.15 / 3.10 就回方式一重建
```

### 3.3 安装 Python 依赖

```bash
# 路径按面板「环境管理」里显示的实际路径改（如 cenkor312）
export VENV=/www/server/pyporject_evn/cenkor
cd /www/wwwroot/admin/backend

$VENV/bin/pip install --upgrade pip
$VENV/bin/pip install -r requirements.txt
```

国内服务器慢时换镜像（一次即可）：

```bash
$VENV/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r requirements.txt
```

> 依赖先装好，下一步的配置自检才能跑。
>
> 面板「安装依赖包」是**逐条 pip 安装**，40 多个包要跑几分钟，安装期间**不要启动项目**，
> 也不要在终端里并发跑 pip（会抢锁）。实测面板会中途报 `string index out of range`
> 并**漏装一部分包**（asyncpg、aiobotocore、psycopg2-binary 等），所以面板装完后
> **务必再用命令行补一遍**：
>
> ```bash
> $VENV/bin/pip install -r requirements.txt
> $VENV/bin/pip check
> ```
>
> 装完先自检：
>
> ```bash
> $VENV/bin/pip list | grep -iE '^(asyncpg|psycopg2-binary|bcrypt|fastapi|structlog) '
> ```
>
> 重点看两个：`asyncpg` 必须存在（缺了启动会 `No module named 'asyncpg'`）；
> `bcrypt` 必须是 **4.x**（requirements 限定了 `<5`），若被面板装成 5.x，手动降级：
>
> ```bash
> $VENV/bin/pip install 'bcrypt>=4.1,<5'
> ```

---

## 四、生成并填写 backend/.env（重点）

后端只认 **`backend/.env`**（不是仓库根目录的 `.env`，也不是 Docker 的 `.env.prod`）。
**密码只在这里生成一次**，后面的 PostgreSQL、Redis、MinIO 都从这里取值，保证三边一致。

### 4.1 先复制模板（必做）

```bash
cd /www/wwwroot/admin/backend
cp -n .env.example .env
```

`cp -n` 表示已存在就不覆盖，避免把线上正在用的 `.env` 冲掉。

> ⚠️ `.env.example` 是 **Docker 版默认值**：端口 `5433 / 6380 / 9002`、
> 主机名 `localhost`、密码全是 `change-me`。**直接启动一定连不上**，
> 必须完成 4.2 和 4.3 两步才能用。

### 4.2 把 Docker 默认值改成本机值

下面的命令会随机生成一套新密码（只含字母数字，不会破坏连接串），
并一次性替换掉模板里的 Docker 端口和 `change-me`：

```bash
cd /www/wwwroot/admin/backend

# 改成你的真实域名（不要保留 example.com）
ADMIN_DOMAIN=admin.example.com
PORTAL_DOMAIN=portal.example.com

PG_PW=$(openssl rand -base64 64 | tr -dc 'A-Za-z0-9' | cut -c1-24)
REDIS_PW=$(openssl rand -base64 64 | tr -dc 'A-Za-z0-9' | cut -c1-24)
MINIO_PW=$(openssl rand -base64 64 | tr -dc 'A-Za-z0-9' | cut -c1-24)
SECRET=$(openssl rand -hex 32)

sed -i \
  -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$PG_PW|" \
  -e "s|^POSTGRES_PORT=.*|POSTGRES_PORT=5432|" \
  -e "s|^DATABASE_URL=.*|DATABASE_URL=postgresql+asyncpg://cenkor:$PG_PW@127.0.0.1:5432/cenkor|" \
  -e "s|^DATABASE_URL_SYNC=.*|DATABASE_URL_SYNC=postgresql+psycopg2://cenkor:$PG_PW@127.0.0.1:5432/cenkor|" \
  -e "s|^REDIS_PASSWORD=.*|REDIS_PASSWORD=$REDIS_PW|" \
  -e "s|^REDIS_PORT=.*|REDIS_PORT=6379|" \
  -e "s|^REDIS_URL=.*|REDIS_URL=redis://:$REDIS_PW@127.0.0.1:6379/5|" \
  -e "s|^MINIO_ROOT_PASSWORD=.*|MINIO_ROOT_PASSWORD=$MINIO_PW|" \
  -e "s|^MINIO_API_PORT=.*|MINIO_API_PORT=9000|" \
  -e "s|^MINIO_CONSOLE_PORT=.*|MINIO_CONSOLE_PORT=9001|" \
  -e "s|^S3_SECRET_KEY=.*|S3_SECRET_KEY=$MINIO_PW|" \
  -e "s|^S3_ENDPOINT=.*|S3_ENDPOINT=http://127.0.0.1:9000|" \
  -e "s|^SECRET_KEY=.*|SECRET_KEY=$SECRET|" \
  -e "s|^CORS_ORIGINS=.*|CORS_ORIGINS=https://$ADMIN_DOMAIN,https://$PORTAL_DOMAIN|" \
  -e "s|^PUBLIC_BASE_URL=.*|PUBLIC_BASE_URL=https://$ADMIN_DOMAIN|" \
  .env

# 立刻记下这四个值，后面建库 / Redis / MinIO 都要用
echo "PG_PW=$PG_PW"
echo "REDIS_PW=$REDIS_PW"
echo "MINIO_PW=$MINIO_PW"
echo "SECRET=$SECRET"
```

对照检查（改完后应全部是本机值）：

| 模板里的 Docker 值 | 面板环境应改成 |
|---|---|
| `POSTGRES_PORT=5433` | `5432` |
| `DATABASE_URL` / `DATABASE_URL_SYNC` 里的 `localhost:5433` | `127.0.0.1:5432` |
| `REDIS_PORT=6380`、`REDIS_URL=redis://localhost:6380/1` | `6379`、带密码的 `redis://:密码@127.0.0.1:6379/5` |
| `MINIO_API_PORT=9002`、`MINIO_CONSOLE_PORT=9003` | `9000`、`9001` |
| `S3_ENDPOINT=http://localhost:9002` | `http://127.0.0.1:9000`（公网访问见 §7.6） |
| 所有 `change-me` / `change-me-32-bytes-min-secret-key-0123456789` | 上面随机生成的值 |
| `COMPOSE_PROJECT_NAME` / `BACKEND_PORT` / `VITE_*` | Docker 构建用，面板部署可忽略，不影响后端启动 |

### 4.3 补齐模板里没有的生产开关

`.env.example` 里**没有** `APP_ENV` / `DEBUG` / `COOKIE_SECURE`，
不补就会以开发模式启动（生产环境会拒绝启动或行为异常）。追加这 4 行：

```bash
cd /www/wwwroot/admin/backend
grep -q '^APP_ENV=' .env || cat >> .env <<'EOF'

# ---- 生产开关（模板未提供，手工补）----
APP_ENV=production
DEBUG=false
COOKIE_SECURE=true
RATE_LIMIT_PER_MINUTE=300
EOF
```

> 飞书 / SMTP / AI / MCP 等可选变量模板里也没有，需要时按 4.4 的键名自行追加。

### 4.4 变量总表

#### 应用与安全

| 变量 | 建议值 | 说明 |
|---|---|---|
| `APP_NAME` | `Cenkor Admin` | 展示名，可留默认 |
| `APP_ENV` | **`production`** | 必改。生产会触发启动安全断言 |
| `DEBUG` | **`false`** | 必改。生产禁止调试模式 |
| `SECRET_KEY` | **`openssl rand -hex 32`** | 必改。**至少 32 字符**，否则 `APP_ENV=production` 时启动直接失败 |
| `SECRET_KEY_OLD` | 空 | 轮换密钥时填旧值，逗号分隔；平时留空 |
| `JWT_ALGORITHM` | `HS256` | 默认即可 |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | `15` | 访问令牌有效期（分钟） |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | 刷新令牌有效期（天） |
| `COOKIE_SECURE` | **`true`** | 生产走 HTTPS 时必开；只用 `http://IP:8002` 调试时临时改 `false` |
| `RATE_LIMIT_PER_MINUTE` | `300` | 单 IP 每分钟限流，可按需调 |

> `APP_ENV=production` 时后端启动会校验：`SECRET_KEY` 长度 ≥ 32 且不是默认值、
> `CORS_ORIGINS` 不含 `*`。任一不满足，进程直接退出——这是故意的，避免带病上线。

#### 数据库

| 变量 | 建议值 | 说明 |
|---|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://cenkor:密码@127.0.0.1:5432/cenkor` | **必改**。异步驱动，后端主用 |
| `DATABASE_URL_SYNC` | `postgresql+psycopg2://cenkor:密码@127.0.0.1:5432/cenkor` | **必改**。同步驱动，迁移 / 脚本用 |
| `DB_POOL_SIZE` | `10` | 连接池大小 |
| `DB_MAX_OVERFLOW` | `20` | 峰值溢出连接数 |
| `DB_ECHO` | `false` | 打印 SQL，生产必须关 |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_HOST` / `POSTGRES_PORT` | 与上面一致 | 后端不直接读，但运维脚本 / 排障工具会读，建议保留 |

#### Redis

| 变量 | 建议值 | 说明 |
|---|---|---|
| `REDIS_URL` | `redis://:密码@127.0.0.1:6379/5` | **必改**。密码为空时写成 `redis://127.0.0.1:6379/5` |

#### MinIO / S3

| 变量 | 建议值 | 说明 |
|---|---|---|
| `S3_ENDPOINT` | `http://服务器IP:9000` 或 `https://minio.域名` | **必改**。必须是浏览器可访问地址，见 §7.6 |
| `S3_API_PORT` | `9000` | 公网访问端口；用子域 443 时可填 `443` |
| `S3_ACCESS_KEY` | `minio` | **必改**，与 `MINIO_ROOT_USER` 一致 |
| `S3_SECRET_KEY` | MinIO 密码 | **必改**，与 `MINIO_ROOT_PASSWORD` 一致 |
| `S3_BUCKET_PUBLIC` | `cenkor-public` | 公开桶（图片、封面） |
| `S3_BUCKET_PRIVATE` | `cenkor-private` | 私有桶（附件、备份） |
| `S3_REGION` | `us-east-1` | MinIO 默认即可 |

#### 域名与 CORS

| 变量 | 建议值 | 说明 |
|---|---|---|
| `CORS_ORIGINS` | `https://admin.域名,https://portal.域名` | **必改**。逗号分隔，**生产禁止 `*`** |
| `PUBLIC_BASE_URL` | `https://admin.域名` | **必改**。对外链接、媒体兜底地址 |
| `PORTAL_PUBLIC_URL` | `https://portal.域名` | 用户中心地址，可留默认 |
| `MARKET_HUB_URL` | `https://portal.cenkor.cn` | 官方应用市场；自建商店时改自己的 |
| `CENKOR_CLOUD_URL` | 空 | 留空 = 本机即授权中心；客户实例才填中心地址 |

#### 飞书 OAuth（可选）

| 变量 | 说明 |
|---|---|
| `FEISHU_APP_ID` | 不用就留空 |
| `FEISHU_APP_SECRET` | 不用就留空 |
| `FEISHU_REDIRECT_URI` | `https://admin.域名/auth/feishu/callback` |

#### SMTP 邮件（可选）

| 变量 | 说明 |
|---|---|
| `SMTP_HOST` / `SMTP_PORT` | 不用就留空 / `587` |
| `SMTP_USER` / `SMTP_PASSWORD` | 邮箱账号与授权码 |
| `SMTP_FROM` | 发件人，如 `noreply@cenkor.cn` |
| `SMTP_USE_TLS` | `true` |

#### AI（可选）

| 变量 | 说明 |
|---|---|
| `AI_ENABLED` | `false` 关闭；`true` 必须同时配 `AI_API_KEY` 才真正可用 |
| `AI_PROVIDER` / `AI_BASE_URL` | OpenAI 兼容协议，可指向 DeepSeek / 通义 / Moonshot 等 |
| `AI_API_KEY` | 密钥，**只放 `.env`，不要写进代码** |
| `AI_CHAT_MODEL` / `AI_EMBED_MODEL` / `AI_EMBED_DIM` | 对话模型 / 向量模型 / 维度 |
| `AI_EMBED_BASE_URL` / `AI_EMBED_API_KEY` | 向量单独走另一家时填；留空 = 与对话共用 |
| `AI_VISION_MODEL` / `AI_IMAGE_*` | 视觉 / 出图能力，留空 = 不启用 |
| `AI_MONTHLY_COST_LIMIT_CNY` | 月度成本上限（元），`0` = 不限 |

> 正式用法是在后台「AI 设置」里添加服务商并绑定模型；`.env` 里的 `AI_*` 只是兜底。

#### MCP / CMS / 升级检查

| 变量 | 建议值 | 说明 |
|---|---|---|
| `MCP_ENABLED` | `true` | 是否启用 MCP 端点 |
| `MCP_API_KEY` | 留空或随机 | 留空则拒绝外部 MCP 调用 |
| `MCP_ALLOW_WRITE` | `true` | `false` 时 Agent 只能读 |
| `CMS_RBAC_ENFORCE` | `true` | 内容引擎权限校验；出问题再临时关 |
| `CMS_STATIC_CACHE` | `false` | 公开页静态缓存，默认关 |
| `CMS_THEME_ALLOW_JS` | `false` | **默认关**。主题自带同源脚本风险高，别轻易开 |
| `RELEASE_CHECK_ENABLED` | `true` | 是否检查新版本 |
| `RELEASE_CHECK_URL` | 空 | 留空回退 `CENKOR_CLOUD_URL`；两者都空 = 不联网检查 |
| `CORE_RELEASES_URL` | 默认 | 在线升级资源清单 |
| `CORE_RELEASES_DOWNLOAD_DIR` | `/www/wwwroot/admin/release` | 升级包下载目录 |

### 4.5 权限

```bash
chown www:www /www/wwwroot/admin/backend/.env
chmod 600 /www/wwwroot/admin/backend/.env
ls -l /www/wwwroot/admin/backend/.env     # 期望 -rw------- www www
```

### 4.6 自检配置（不启动服务也能查）

```bash
cd /www/wwwroot/admin/backend
export VENV=/www/server/pyporject_evn/cenkor

PYTHONPATH=src $VENV/bin/python3 - <<'PY'
from cenkor_admin.core.config import get_settings
s = get_settings()
print("APP_ENV      :", s.APP_ENV)
print("DEBUG        :", s.DEBUG)
print("SECRET_KEY 长度:", len(s.SECRET_KEY))
print("DATABASE_URL :", s.DATABASE_URL.split("@")[-1])
print("REDIS_URL    :", s.REDIS_URL.split("@")[-1])
print("S3_ENDPOINT  :", s.S3_ENDPOINT)
print("CORS         :", s.cors_origins_list)
PY
```

> 输出里密码段已被截掉；确认库地址、端口、桶 endpoint、CORS 都对。
> 这段只读配置、不启动服务；`APP_ENV=production` 的密钥长度校验在**服务启动时**才执行。

### 4.7 备选：脚本生成（可跳过 4.1～4.3）

不想手工 sed，也可以让脚本直接写一份完整的 `.env`（会覆盖已有文件）：

```bash
cd /www/wwwroot/admin
ADMIN_DOMAIN=admin.你的域名.com \
PORTAL_DOMAIN=portal.你的域名.com \
bash scripts/gen-panel-env.sh --force
```

脚本会打印建库 SQL、Redis `requirepass`、MinIO 环境变量，照着抄即可。
两种方式**选一种**，不要混用；脚本会重建一份带自己注释的 `.env`。

---

## 五、PostgreSQL：建库与建用户

### 5.1 从 .env 取数据库密码

不要另编一个密码——直接用 §4 生成的那个，保证 `.env` 与数据库一致：

```bash
cd /www/wwwroot/admin/backend
PG_PW=$(grep -E '^POSTGRES_PASSWORD=' .env | cut -d= -f2-)
echo "$PG_PW"
```

> 这里读的是 §4.2 生成并写进 `.env` 的密码；先确认它已不是 `change-me`。
> 密码别带 `@`、`/`、`:` 等会破坏连接串的字符；§4.2 的命令只保留字母数字。

### 5.2 建库、建用户

宝塔的 PostgreSQL 超级用户是 `postgres`。在面板 **终端** 执行：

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

> PostgreSQL 15+ 默认收回 `public` schema 的建表权限，所以 `OWNER` 和 `GRANT` 不能省，
> 否则迁移会报 `permission denied for schema public`。
>
> 已经有 `cenkor` 用户、只想改密码时：
> `/www/server/pgsql/bin/psql -U postgres -c "ALTER USER cenkor WITH PASSWORD '新密码';"`

### 5.3 验证

```bash
cd /www/wwwroot/admin/backend
PG_PW=$(grep -E '^POSTGRES_PASSWORD=' .env | cut -d= -f2-)

/www/server/pgsql/bin/psql "postgresql://cenkor:$PG_PW@127.0.0.1:5432/cenkor" \
  -c "select current_user, current_database();"
```

能返回 `cenkor | cenkor` 就通过。

### 5.4 如果报 `no pg_hba.conf entry`

面板 → **数据库 → PostgreSQL → 配置修改**，确认有这一行（保存后重载 PostgreSQL）：

```ini
host    cenkor    cenkor    127.0.0.1/32    md5
```

> 只给本机连接就够，**不要**为了省事写成 `0.0.0.0/0`。

### 5.5 创建 pgvector 扩展（可选）

前提是 §2.3 已经编译安装 pgvector：

```bash
/www/server/pgsql/bin/psql -U postgres -d cenkor \
  -c "CREATE EXTENSION IF NOT EXISTS vector;"

# 应输出 0.8.0
/www/server/pgsql/bin/psql -U postgres -d cenkor \
  -c "SELECT extversion FROM pg_extension WHERE extname = 'vector';"
```

> 没装也能启动后端，只是 AI 语义检索不可用；后补时装完扩展重启后端即可。

---

## 六、Redis：设置密码

### 6.1 从 .env 取密码并写入配置

```bash
cd /www/wwwroot/admin/backend
REDIS_PW=$(sed -n 's#^REDIS_URL=redis://:\(.*\)@127\.0\.0\.1:6379/.*#\1#p' .env)
echo "$REDIS_PW"
```

面板 → **软件商店 → Redis → 设置 → 配置修改**，加入一行：

```ini
requirepass 你刚从 .env 取到的密码
```

同时确认：

```ini
bind 127.0.0.1
protected-mode yes
```

保存 → **重载 Redis**。

### 6.2 验证

```bash
cd /www/wwwroot/admin/backend
REDIS_PW=$(sed -n 's#^REDIS_URL=redis://:\(.*\)@127\.0\.0\.1:6379/.*#\1#p' .env)

redis-cli -h 127.0.0.1 -p 6379 -a "$REDIS_PW" ping     # 期望 PONG

# 不带密码应被拒绝
redis-cli -h 127.0.0.1 -p 6379 ping                    # 期望 NOAUTH
```

> 本项目惯用 **db5**（`REDIS_URL=.../5`），与机器上其他项目隔离。
> 独占 Redis 时改成 `/0` 也行，`.env` 与连接串保持一致即可。

---

## 七、MinIO：宿主机安装、启动与建桶

MinIO 是**必需**的：CMS 的图片、附件都走对象存储。

### 7.1 下载二进制

```bash
mkdir -p /usr/local/bin
curl -fsSL -o /usr/local/bin/minio \
  https://dl.min.io/server/minio/release/linux-amd64/minio
chmod +x /usr/local/bin/minio
/usr/local/bin/minio --version
```

> ARM 服务器把 `linux-amd64` 换成 `linux-arm64`。

### 7.2 建系统用户与数据目录

```bash
id minio-user >/dev/null 2>&1 || useradd -r -s /sbin/nologin minio-user
mkdir -p /var/minio/data
chown -R minio-user:minio-user /var/minio
```

### 7.3 写账号密码

直接用 `.env` 里的那组，别再另设：

```bash
cd /www/wwwroot/admin/backend
MINIO_USER=$(grep -E '^S3_ACCESS_KEY=' .env | cut -d= -f2-)
MINIO_PW=$(grep -E '^S3_SECRET_KEY=' .env | cut -d= -f2-)

cat > /etc/default/minio <<EOF
MINIO_ROOT_USER=$MINIO_USER
MINIO_ROOT_PASSWORD=$MINIO_PW
EOF
chmod 600 /etc/default/minio
```

### 7.4 写 systemd 服务

`/etc/systemd/system/minio.service`：

```ini
[Unit]
Description=MinIO Object Storage
After=network.target

[Service]
User=minio-user
Group=minio-user
EnvironmentFile=/etc/default/minio
ExecStart=/usr/local/bin/minio server /var/minio/data --address 127.0.0.1:9000 --console-address 127.0.0.1:9001
Restart=always
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
```

启动：

```bash
systemctl daemon-reload
systemctl enable --now minio
systemctl status minio --no-pager

curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:9000/minio/health/live   # 200
```

### 7.5 建桶

后端首次上传会自动 `create_bucket`，但**「公开读」策略不会自动设**，
图片需要匿名可读，所以建议手动建一次（用 `mc`）：

```bash
curl -fsSL -o /usr/local/bin/mc https://dl.min.io/client/mc/release/linux-amd64/mc
chmod +x /usr/local/bin/mc

cd /www/wwwroot/admin/backend
MINIO_USER=$(grep -E '^S3_ACCESS_KEY=' .env | cut -d= -f2-)
MINIO_PW=$(grep -E '^S3_SECRET_KEY=' .env | cut -d= -f2-)

mc alias set local http://127.0.0.1:9000 "$MINIO_USER" "$MINIO_PW"
mc mb -p local/cenkor-public local/cenkor-private
mc anonymous set download local/cenkor-public
mc ls local
```

### 7.6 `S3_ENDPOINT` 到底填什么？（关键）

`S3_ENDPOINT` **不是**只给后端看的——前端拿到的图片地址、预签名上传地址都由它拼出来。
所以它必须是**浏览器也能访问到的地址**。

**方案 A：直接暴露 9000 端口（最简单）**

```ini
S3_ENDPOINT=http://服务器公网IP:9000
```

同时把 systemd 的 `--address 127.0.0.1:9000` 改成 `--address :9000`，重启 minio，
并在防火墙 / 云安全组放行 9000。

**方案 B：绑定独立子域（推荐，不暴露端口）**

1. 新增解析：`minio.cenkor.cn → 服务器 IP`
2. 宝塔新建「反向代理」站点，目标 `http://127.0.0.1:9000`，**必须保留 Host 头**
   （S3 签名包含 Host，改了就 `SignatureDoesNotMatch`）：

```nginx
location / {
    proxy_pass http://127.0.0.1:9000;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    client_max_body_size 200m;
}
```

3. `.env` 写：

```ini
S3_ENDPOINT=https://minio.cenkor.cn
```

> 不要用 `https://admin.cenkor.cn/s3` 这种**带路径前缀**的写法：
> Nginx 去掉前缀会改变签名路径，导致所有上传/下载 403。

---

## 八、数据库迁移与管理员初始化

> 此时 PostgreSQL、Redis、MinIO 都应已就绪，`backend/.env` 也已填好。

### 8.1 数据库迁移

```bash
cd /www/wwwroot/admin/backend
export VENV=/www/server/pyporject_evn/cenkor

$VENV/bin/alembic upgrade heads
$VENV/bin/alembic current          # 应与 upgrade 输出的 head 一致
```

> 后端启动时（lifespan）也会自动执行一次 `alembic upgrade heads`。
> 但**首次部署请先手动跑一遍**：迁移报错时你能看到完整日志，而不是藏在启动日志里。
> 注意是 **`heads`**（复数），仓库的迁移图有多个 head。

### 8.2 初始化管理员与种子数据

```bash
cd /www/wwwroot/admin/backend
export VENV=/www/server/pyporject_evn/cenkor

PYTHONPATH=src $VENV/bin/python3 -m cenkor_admin.scripts.seed
```

输出示例（**口令只打印这一次**）：

```
  已创建管理员：admin@cenkor.cn
  初始密码    ：Xk9m...（随机）
```

想指定口令，先临时导出环境变量再执行：

```bash
CENKOR_ADMIN_PASSWORD='你的强口令' \
PYTHONPATH=src $VENV/bin/python3 -m cenkor_admin.scripts.seed
```

### 8.3 忘了管理员口令

```bash
cd /www/wwwroot/admin
bash scripts/reset-admin-password.sh                        # 随机生成并打印
bash scripts/reset-admin-password.sh --password '新口令'     # 指定新口令
```

> 该脚本默认使用 `/www/server/pyporject_evn/cenkor/bin/python3`，并自动读取 `backend/.env`。
> 环境路径不同就用 `BACKEND_PYTHON=/你的/venv/bin/python3 bash scripts/reset-admin-password.sh`。

### 8.4 先手工验证后端

```bash
cd /www/wwwroot/admin/backend
export VENV=/www/server/pyporject_evn/cenkor

PYTHONPATH=src $VENV/bin/python3 -m uvicorn cenkor_admin.main:app \
  --host 127.0.0.1 --port 8002 \
  --app-dir /www/wwwroot/admin/backend/src
```

另开一个终端：

```bash
curl -s http://127.0.0.1:8002/api/health
```

返回 `{"status":"ok", ...}` 后 **Ctrl+C 停掉**，交给宝塔托管。

---

## 九、宝塔添加 Python 项目

网站 → **Python 项目 → 添加项目**，逐项填：

| 字段 | 值 | 说明 |
|---|---|---|
| 项目名称 | `cenkoradmin` | 任意（你截图里的名字就行），和日志目录对应 |
| Python 环境 | `cenkor` | 必须带「**虚拟环境**」标签，版本 3.11 / 3.12；显示 3.15 先去 §3.2 重建 |
| 启动方式 | **命令行启动** | 最省事 |
| 项目路径 | `/www/wwwroot/admin/backend` | **不是**仓库根目录 |
| 启动命令 | 见下 | **必须带 `--app-dir`** |
| 环境变量 | **从文件加载** → `/www/wwwroot/admin/backend/.env` | 面板没有「从文件加载」选项时见下方说明 |
| 启动用户 | `www` | 与 `.env` 属主一致 |
| 安装依赖包 | `/www/wwwroot/admin/backend/requirements.txt` | 已装过可不勾 |

> 新版面板没有「运行目录」时，靠启动命令里的 `cd` / `--app-dir` 固定工作目录，
> 避免后端误读仓库根目录的 `.env`。
>
> 如果「环境变量」只能逐条填键值，就把 `backend/.env` 里的 `APP_ENV`、`DEBUG`、
> `SECRET_KEY`、`DATABASE_URL`、`REDIS_URL`、`S3_*`、`CORS_ORIGINS` 逐项填进去；
> 能选「从文件加载」就优先用文件，改配置不用再动面板。

**启动命令（照抄）：**

```bash
/www/server/pyporject_evn/cenkor/bin/python3 -m uvicorn cenkor_admin.main:app \
  --host 127.0.0.1 --port 8002 \
  --app-dir /www/wwwroot/admin/backend/src
```

> 模块名是 `cenkor_admin.main:app`（包目录 `backend/src/cenkor_admin`），**不是** `admin.main:app`。
> 依赖没装进 venv 时必须带 `--app-dir`，否则报 `ModuleNotFoundError: No module named 'cenkor_admin'`。

**要访问日志落盘时**，追加：

```bash
  --log-config /www/wwwroot/admin/backend/logconf/hub_logging.yaml
```

> 该 yaml 里的 `filename` 写死成了 `/www/wwwroot/cenkor-admin/backend/logs/...`（开发机路径）。
> 新服务器先替换并建目录，否则 FileHandler 建不了文件、进程直接起不来：
>
> ```bash
> cd /www/wwwroot/admin/backend
> sed -i 's#/www/wwwroot/cenkor-admin/backend#/www/wwwroot/admin/backend#g' logconf/hub_logging.yaml
> mkdir -p logs && chown www:www logs
> ```

### 9.1 为什么不能加 `--workers`

后端启动的 lifespan 里会执行数据库迁移、初始化存储等操作。开多个 worker 会**并发跑迁移**，
轻则报锁冲突，重则迁移到一半失败。单进程 + Nginx 反代足够本项目使用。

### 9.2 重启与日志

- **重启**：Python 项目 → `cenkor` → 重启
- **日志**：项目详情页 → 日志；`error.log` 里出现
  `ModuleNotFoundError: No module named 'admin'` 就是启动命令模块名写错了，
  改成 `cenkor_admin.main:app`；出现 `Got unexpected extra arguments` 说明启动命令被换行/空格拆断了，保持单行。
- **改代码后必须重启**，否则新接口 404

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8002/api/health   # 200
```

---

## 十、Celery 进程守护（可选）

发邮件、缩略图、审计归档等异步任务在 Celery 里。不启动不影响站点访问，只是任务一直排队。

面板 → **软件商店 → 进程守护管理器（Supervisor）** → 添加守护进程：

| 字段 | 值 |
|---|---|
| 名称 | `cenkor-celery` |
| 启动用户 | `www` |
| 运行目录 | `/www/wwwroot/admin/backend` |
| 启动命令 | 见下 |

```bash
set -a; . /www/wwwroot/admin/backend/.env; set +a
export PYTHONPATH=/www/wwwroot/admin/backend/src
exec /www/server/pyporject_evn/cenkor/bin/python3 -m celery \
  -A cenkor_admin.core.celery_app:celery_app worker \
  -l info --concurrency 2
```

> 若守护进程不支持多行命令，写成一行（用 `;` 连接），或把上面三行存成
> `/www/wwwroot/admin/scripts/celery-panel.sh` 后让守护进程调用它。

---

## 十一、构建前端 dist

### 11.1 装依赖（仓库根，只装一次）

```bash
cd /www/wwwroot/admin
npm ci        # 这是 npm workspaces，锁文件只有根目录的 package-lock.json
```

> 不要在 `frontend/admin-web/` 里单独 `npm install`，容易产生不一致的依赖树。

### 11.2 构建

```bash
cd /www/wwwroot/admin
bash scripts/build-frontends.sh
```

产物：

```
frontend/admin-web/dist/       → 管理后台站点根目录
frontend/portal-web/dist/      → 用户中心（源码私有，开源仓库会自动跳过）
frontend/landing-web/dist/     → 品牌落地页（同步到 frontend/landing/）
```

> 同域反代 `/api/` 时**不要**设 `VITE_API_BASE_URL`（留空即走同域）。
> 只有 API 独立子域时才用 `VITE_API_BASE_URL=https://api.域名 bash scripts/build-frontends.sh`。

### 11.3 每次改前端后

```bash
cd /www/wwwroot/admin
git pull
npm ci                     # 依赖有变化时
bash scripts/build-frontends.sh
```

**无需重启 Nginx**，浏览器 Ctrl+F5 强刷即可。

---

## 十二、宝塔建站：静态站点 + API 反代 + SSL

### 12.1 添加站点

**网站 → 添加站点**：

| 字段 | 值 |
|---|---|
| 域名 | `admin.cenkor.cn` |
| 根目录 | `/www/wwwroot/admin/frontend/admin-web/dist` |
| FTP / 数据库 | 不创建 |
| PHP | **纯静态**（或关闭 PHP） |

### 12.2 伪静态（SPA 路由回退）

网站 → `admin.cenkor.cn` → 设置 → **伪静态**，粘贴
[`deploy/baota/rewrite-admin.conf`](../deploy/baota/rewrite-admin.conf) 全部内容：

```nginx
# 宝塔 · 伪静态
# ⚠️ 不要写 location /，否则会与主配置 duplicate location "/"

set $spa_fallback 0;
if ($uri !~ ^/api/) {
    set $spa_fallback 1;
}
# 应用插件静态资源（反代到后端），不能回退到 index.html
if ($uri ~ ^/\.app-assets/) {
    set $spa_fallback 0;
}
# 品牌落地页（独立静态目录）
if ($uri ~ ^/landing) {
    set $spa_fallback 0;
}
# 独立文本文件
if ($uri ~ ^/(robots\.txt|sitemap\.xml|llms\.txt)$) {
    set $spa_fallback 0;
}
if (!-e $request_filename) {
    set $spa_fallback "${spa_fallback}1";
}
if ($spa_fallback = 11) {
    rewrite ^ /index.html last;
}
```

> 不要在这里写 `location /`，会和站点主配置冲突（报 `duplicate location "/"`）。

### 12.3 API 反代

网站 → 设置 → **配置文件**，在 `server { ... }` 内、现有 `location` 块之外追加
[`deploy/baota/server-snippet-admin-api.conf`](../deploy/baota/server-snippet-admin-api.conf) 的三段：

```nginx
# 1. 后端 API
location /api/ {
    client_max_body_size 50m;
    proxy_pass http://127.0.0.1:8002/api/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}

# 2. WebSocket 通知
location /api/v1/ws/ {
    proxy_pass http://127.0.0.1:8002/api/v1/ws/;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_read_timeout 86400s;
}

# 3. 应用插件前端资源
#    缺这条时，已安装插件应用（云存储等）的前端路由会 404
location ^~ /.app-assets/ {
    proxy_pass http://127.0.0.1:8002;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
}
```

保存 → **重载 Nginx**。

### 12.4 SSL

网站 → 域名 → **SSL → Let's Encrypt → 申请**，勾选「强制 HTTPS」。

> 申请 SSL 后再确认 `.env`：
> `CORS_ORIGINS`、`PUBLIC_BASE_URL` 都用 `https://`，`COOKIE_SECURE=true`。

### 12.5 用户中心（可选）

> `portal-web` 是**私有商店前台**，源码不在开源仓库（`.gitignore` 排除）。
> 开源部署直接跳过本节，前台走 `MARKET_HUB_URL` 指向的官方商店。

有源码时与 admin 完全对称：

| 字段 | 值 |
|---|---|
| 域名 | `portal.cenkor.cn` |
| 根目录 | `/www/wwwroot/admin/frontend/portal-web/dist` |
| 伪静态 | [`deploy/baota/rewrite-portal.conf`](../deploy/baota/rewrite-portal.conf) |
| API 反代 | [`deploy/baota/server-snippet-portal-api.conf`](../deploy/baota/server-snippet-portal-api.conf) |

---

## 十三、验收清单

按顺序勾选：

- [ ] `systemctl is-active postgresql redis minio` —— 三个都 `active`
- [ ] `psql "postgresql://cenkor:密码@127.0.0.1:5432/cenkor" -c 'select 1;'` —— 返回 1
- [ ] `redis-cli -a '密码' ping` —— `PONG`
- [ ] `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:9000/minio/health/live` —— `200`
- [ ] `curl http://127.0.0.1:8002/api/health` —— `"status":"ok"`
- [ ] 宝塔 Python 项目 `cenkor` —— 运行中，日志无报错
- [ ] `https://admin.cenkor.cn/login` —— 页面正常
- [ ] 用 `admin@cenkor.cn` + 初始口令能登录
- [ ] 登录后立即在后台改成自己的口令
- [ ] 刷新子路由（如 `/system/users`）—— 不 404（伪静态生效）
- [ ] F12 → Network：接口走 `https://admin.cenkor.cn/api/v1/...`，不是 `:8002` 直连
- [ ] 上传一张图片 —— 成功，且图片 URL 能打开（MinIO 公开桶 + `S3_ENDPOINT` 正确）
- [ ] 若装了 pgvector：`select extversion from pg_extension where extname='vector';` 有值

---

## 十四、日常发布与运维

### 14.1 只改前端

```bash
cd /www/wwwroot/admin
git pull
npm ci                       # 依赖有变化时
bash scripts/build-frontends.sh
# 宝塔无需重启，用户强刷即可
```

### 14.2 只改后端

```bash
cd /www/wwwroot/admin
git pull
export VENV=/www/server/pyporject_evn/cenkor
cd backend
$VENV/bin/pip install -r requirements.txt     # 依赖有变化时
$VENV/bin/alembic upgrade heads
# 然后：宝塔 → Python 项目 → cenkor → 重启
```

### 14.3 备份

```bash
cd /www/wwwroot/admin
bash scripts/backup.sh
```

数据库单独备份：

```bash
/www/server/pgsql/bin/pg_dump -U cenkor -h 127.0.0.1 cenkor \
  | gzip > /www/backup/cenkor-$(date +%F-%H%M).sql.gz
```

### 14.4 日志位置

| 位置 | 看什么 |
|---|---|
| 宝塔 → Python 项目 → cenkor → 日志 | 后端 stdout / stderr |
| 宝塔 → 网站 → admin.cenkor.cn → 日志 | Nginx access / error |
| `journalctl -u minio -n 100` | MinIO |
| 宝塔 → 软件商店 → Redis → 日志 | Redis |
| `/www/server/pgsql/data/log/` | PostgreSQL |

### 14.5 8002 被旧进程占用

```bash
ss -tlnp | grep ':8002 '

# 面板部署正常停服务用「Python 项目 → 停止」；下面的 kill 只清理脚本残留
for pid in $(ss -tlnp | grep ':8002 ' | grep -oP 'pid=\K[0-9]+' | sort -u); do kill "$pid"; done
sleep 2
for pid in $(ss -tlnp | grep ':8002 ' | grep -oP 'pid=\K[0-9]+' | sort -u); do kill -9 "$pid"; done
```

---

## 十五、常见问题

### Q1：首页显示 `{"detail":"Not Found"}`

整站反代到了 8002，而不是只反代 `/api/`。删掉 `location / { proxy_pass ...; }`，
只保留 `location /api/`，并确认站点根目录指向 `dist`。

### Q2：宝塔报 `duplicate location "/"`

伪静态里写了 `location /`。伪静态只保留 §12.2 的 `if + rewrite`。

### Q3：启动报 `生产配置安全检查未通过`

`APP_ENV=production` 但：
- `SECRET_KEY` 仍是默认值或不足 32 字符 → 重新 `openssl rand -hex 32`；
- `CORS_ORIGINS` 含 `*` → 改成明确域名。

### Q4：`password authentication failed for user "cenkor"`

1. `backend/.env` 里的密码与面板/`ALTER USER` 设的不一致；
2. 还留着 `.env.example` 的 Docker 端口（`5433` / `6380` / `9002`）没按 §4.2 改；
3. `pg_hba.conf` 没有 `127.0.0.1/32 md5`。

### Q5：Redis 报 `NOAUTH Authentication required` / `AUTH failed`

`.env` 的 `REDIS_URL` 没带密码，或密码与 `requirepass` 不一致。格式：

```ini
REDIS_URL=redis://:密码@127.0.0.1:6379/0
```

### Q6：上传失败 / `SignatureDoesNotMatch`

`S3_ACCESS_KEY` / `S3_SECRET_KEY` 与 MinIO 的 `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` 不一致；
或 Nginx 反代 MinIO 时改了 `Host` 头。改完重启 Python 项目。

### Q7：图片 403 / 打不开

1. `cenkor-public` 桶没设匿名读：`mc anonymous set download local/cenkor-public`；
2. `S3_ENDPOINT` 写成了 `127.0.0.1`，浏览器访问不到 —— 改成公网地址或 MinIO 子域。

### Q8：`ModuleNotFoundError: cenkor_admin`

启动命令少了 `--app-dir /www/wwwroot/admin/backend/src`，或 Python 环境选错。

### Q9：迁移报 `permission denied for schema public`

建库时没把 schema 交给 `cenkor`：

```sql
\c cenkor
ALTER SCHEMA public OWNER TO cenkor;
GRANT ALL ON SCHEMA public TO cenkor;
```

### Q10：登录成功但立刻退出

`COOKIE_SECURE=true` 但当前用 `http://` 访问（Cookie 不会回传）；
或改过 `SECRET_KEY` 导致旧 token 失效。用 HTTPS 访问，清 localStorage 后重登。

### Q11：Python 项目列表里看不到后端

若你用 Docker 跑 backend，它不会出现在面板 Python 项目里。本指南走的是宝塔 Python 项目，
按 §9 添加即可。

---

## 附录 A：完整 .env 参考

正常流程是 §4.1 `cp .env.example .env` 再按 §4.2 / §4.3 修改，**不需要**手抄本附录。
本附录只用于需要从零写、或想核对「生产环境应该长什么样」时对照，把 `CHANGE_ME_*` 换成真实值：

```ini
# =============================================================
# Cenkor Admin · 宝塔面板（宿主机 + 宝塔）生产环境
# 权限 600，禁止提交 git
# =============================================================

# ---- 应用 ----
APP_NAME=Cenkor Admin
APP_ENV=production
DEBUG=false

# ---- 安全 ----
SECRET_KEY=CHANGE_ME_openssl_rand_hex_32
SECRET_KEY_OLD=
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
COOKIE_SECURE=true
RATE_LIMIT_PER_MINUTE=300

# ---- PostgreSQL ----
POSTGRES_DB=cenkor
POSTGRES_USER=cenkor
POSTGRES_PASSWORD=CHANGE_ME_PG_PASSWORD
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5432
DATABASE_URL=postgresql+asyncpg://cenkor:CHANGE_ME_PG_PASSWORD@127.0.0.1:5432/cenkor
DATABASE_URL_SYNC=postgresql+psycopg2://cenkor:CHANGE_ME_PG_PASSWORD@127.0.0.1:5432/cenkor
DB_POOL_SIZE=10
DB_MAX_OVERFLOW=20
DB_ECHO=false

# ---- Redis ----
REDIS_URL=redis://:CHANGE_ME_REDIS_PASSWORD@127.0.0.1:6379/5

# ---- MinIO ----
S3_ENDPOINT=http://CHANGE_ME_SERVER_IP:9000
S3_API_PORT=9000
S3_ACCESS_KEY=minio
S3_SECRET_KEY=CHANGE_ME_MINIO_PASSWORD
S3_BUCKET_PUBLIC=cenkor-public
S3_BUCKET_PRIVATE=cenkor-private
S3_REGION=us-east-1

# ---- 域名 / CORS ----
PUBLIC_BASE_URL=https://admin.CHANGE_ME_DOMAIN
PORTAL_PUBLIC_URL=https://portal.CHANGE_ME_DOMAIN
CORS_ORIGINS=https://admin.CHANGE_ME_DOMAIN,https://portal.CHANGE_ME_DOMAIN
MARKET_HUB_URL=https://portal.cenkor.cn
CENKOR_CLOUD_URL=

# ---- 飞书（可选）----
FEISHU_APP_ID=
FEISHU_APP_SECRET=
FEISHU_REDIRECT_URI=https://admin.CHANGE_ME_DOMAIN/auth/feishu/callback

# ---- SMTP（可选）----
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=noreply@cenkor.cn
SMTP_USE_TLS=true

# ---- AI（可选）----
AI_ENABLED=false
AI_PROVIDER=openai
AI_BASE_URL=https://api.openai.com/v1
AI_API_KEY=
AI_CHAT_MODEL=gpt-4o-mini
AI_EMBED_MODEL=text-embedding-3-small
AI_EMBED_BASE_URL=
AI_EMBED_API_KEY=
AI_EMBED_DIM=1536
AI_VISION_MODEL=
AI_IMAGE_BASE_URL=
AI_IMAGE_API_KEY=
AI_IMAGE_MODEL=
AI_MONTHLY_COST_LIMIT_CNY=0

# ---- MCP / CMS ----
MCP_ENABLED=true
MCP_API_KEY=
MCP_ALLOW_WRITE=true
CMS_RBAC_ENFORCE=true
CMS_STATIC_CACHE=false
CMS_THEME_ALLOW_JS=false

# ---- 升级检查 ----
RELEASE_CHECK_ENABLED=true
RELEASE_CHECK_URL=
CORE_RELEASES_URL=https://cenkor.cn/api/releases.json
CORE_RELEASES_DOWNLOAD_DIR=/www/wwwroot/admin/release
```

---

## 附录 B：端口与路径速查

| 项 | 值 |
|---|---|
| 仓库目录 | `/www/wwwroot/admin` |
| 后端目录 | `/www/wwwroot/admin/backend` |
| 环境文件 | `/www/wwwroot/admin/backend/.env` |
| Python 环境 | `/www/server/pyporject_evn/cenkor` |
| 后端端口 | `127.0.0.1:8002` |
| admin dist | `frontend/admin-web/dist` |
| portal dist | `frontend/portal-web/dist` |
| PostgreSQL | `127.0.0.1:5432`，库/用户 `cenkor` |
| Redis | `127.0.0.1:6379`，db5 |
| MinIO | `127.0.0.1:9000`（API）/ `9001`（控制台） |
| nginx vhost | `/www/server/panel/vhost/nginx` |
| 证书目录 | `/www/server/panel/vhost/cert` |

---

## 附录 C：面板「添加 Python 项目」填写表

| 字段 | 填什么 |
|---|---|
| 项目名称 | `cenkor` |
| Python 环境 | `cenkor`（3.11 / 3.12） |
| 框架 | FastAPI（或「其他」） |
| 启动方式 | 命令行启动 |
| 项目路径 | `/www/wwwroot/admin/backend` |
| 运行目录 | `/www/wwwroot/admin/backend` |
| 环境变量 | 从文件加载 → `/www/wwwroot/admin/backend/.env` |
| 启动用户 | `www` |
| 安装依赖包 | `/www/wwwroot/admin/backend/requirements.txt` |

```bash
/www/server/pyporject_evn/cenkor/bin/python3 -m uvicorn cenkor_admin.main:app \
  --host 127.0.0.1 --port 8002 \
  --app-dir /www/wwwroot/admin/backend/src
```

> **不要**加 `--workers`；**不要**用 `deploy/baota/cenkor-backend.host.env`
> （那是 Docker 中间件端口映射用的）。

---

**管理员账号：** `admin@cenkor.cn`（**没有默认口令**，初始口令随机生成、只打印一次；
忘了执行 `bash scripts/reset-admin-password.sh` 重置）。
