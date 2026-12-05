# 升级指南（UPGRADE）

本文说明 **Cenkor Admin 核心平台** 发布新版本后，不同部署方式如何升级，以及维护者如何发版。

> 先分清两层"升级"：
> - **可插拔应用**（ERP / MES / CRM 等）：在后台「应用中心 / 应用商店」用授权码一键 OTA 升级，**免重启**。见 [dev_guide.md](dev_guide.md)。
> - **核心平台**（backend + admin-web + portal-web）：本文主题。核心改动涉及进程本身、数据库结构、前端产物，需"换代码 → 迁移 → 重启"。

---

## 一、我怎么知道有新版本？

- 升级到最新版后，平台会向官方中心查询最新版本（`GET /api/v1/release/latest`），与本地版本比较。
- 有新版本时，**管理后台工作台**顶部会出现"🆙 发现新版本 x.y.z"横幅，附「查看升级方式」「更新日志」链接。
- 检查逻辑：由环境变量 `RELEASE_CHECK_URL`（留空回退 `CENKOR_CLOUD_URL`）指向官方云；两者都留空 = 本机即中心，不联网检查。结果缓存 6 小时（`RELEASE_CHECK_TTL_HOURS`）。
- 关闭某版本提示后，同一版本不再打扰；有新版本号会再次提示。

---

## 二、用户升级：按部署方式选择

> 本机生产用的是 **B. 宿主机 / 宝塔 venv 部署**。A（Docker）留给交付环境。

### A. Docker 部署（交付环境用）

```bash
docker compose -f docker-compose.baota.yml pull      # 拉取最新镜像（:latest 或指定版本 tag）
docker compose -f docker-compose.baota.yml up -d      # 滚动更新，启动时自动 alembic upgrade heads
```

回滚：把镜像 tag 换回旧版本号再 `up -d` 即可。

### B. 宿主机 / 宝塔 venv 部署（**本机生产用的是这种**）

```bash
# 方式 1：从 GitHub Release 下载核心包升级（<date> 为发版日期，如 20260924）
bash scripts/upgrade.sh --url https://github.com/likele001/cenkor-admin/releases/download/v0.2.0/cenkor-admin-core-0.2.0-<date>.tar.gz

# 方式 2：已有核心包
bash scripts/upgrade.sh --tar /path/to/cenkor-admin-core-0.2.0.tar.gz

# 方式 3：Git 仓库用户
bash scripts/upgrade.sh --git
```

脚本流程：**备份数据库 → 覆盖代码（保留 .env / uploads / logs）→ pip 安装依赖 → alembic 迁移 → 重启后端 → 健康检查**。任一步失败即中止并提示回滚用的备份文件路径。

常用参数：`--skip-backup`（跳过备份）、`--python <路径>`（指定 venv python）。

### B-3. 增量包升级（推荐日常小版本）

全量核心包每次约 4~5MB，且会覆盖整棵源码树；日常小版本建议用**增量包**，只带两个版本之间有变化的文件。

**发版方生成**（在 `to` 版本的工作区执行，前端有改动需先构建 `admin-web/dist`）：

```bash
git checkout v0.7.2
bash scripts/package-patch.sh v0.7.1 v0.7.2
# 产物：release/cenkor-admin-patch-0.7.1-to-0.7.2-<date>.tar.gz
```

包内含：`manifest.json`（版本、逐文件 sha256、删除清单、依赖/前端/新增环境变量）、`files/`（仅变更文件与新增迁移）、
`delete.txt`、`PATCH.md`；前端有改动时以 `dist.tar.gz` 整包交付，应用端整目录替换，避免 hash 资源残留。

发版流水线（`.github/workflows/release.yml`）在存在上一版 tag 时会自动生成增量包并随 Release 一起上传；首次发版或没有上一版 tag 时只发全量包。

**部署方应用**：

```bash
bash scripts/upgrade.sh --patch /path/to/cenkor-admin-patch-0.7.1-to-0.7.2-<date>.tar.gz
bash scripts/upgrade.sh --patch <包> --dry-run     # 只校验版本与哈希
bash scripts/upgrade.sh --patch <包> --allow-git   # 仅限确需在 git 工作区打补丁（会弄脏工作区）
```

应用流程：**校验当前版本 == from（不匹配直接拒绝）→ 校验文件哈希 → 备份数据库/代码快照/环境变量
→ 覆盖变更 → 执行删除清单 → 追加新增 `.env` 键（只补缺失、不覆盖已有值）→ 按需 pip → alembic
→ 重启 → 健康检查**；任一步失败自动还原代码、`dist` 与 `.env`，并提示数据库回滚命令。

健康检查会比对 `/api/health` 返回的 `version` 必须等于目标版本；宝塔托管的项目
`restart-backend-host.sh` 会主动拒跑，脚本此时**不回滚**（文件与迁移已生效），
而是提示到面板「Python 项目 → 重启」后再验证。

约定：

- **必须逐版应用**：`0.7.1 → 0.7.2 → 0.7.3`，不能跳版；跨多版请用全量核心包。
- 不触碰 `.env`、`uploads`、`logs`、`var/`、用户自定义主题，也不含未跟踪文件。
- 全量核心包保留作为首次安装与回滚兜底。

### B-2. 后台面板在线升级（仅 git 部署可用）

管理后台「系统 → 在线升级」是上面 git 路径的图形化入口，顺序更完整：

```text
git fetch
  → git pull --ff-only
  → pip install -r requirements.txt     （仅当 requirements.txt 有变更）
  → alembic upgrade heads
  → 重建前端 dist                        （仅当 frontend/ 或 docs/ 有变更）
  → 提示手动重启后端
```

几点要知道的：

- **先点「预演检查」**。dry-run 会列出待更新提交，并提前算出这次要不要装依赖、要不要重建前端 ——
  这两步耗时差一个量级（几秒 vs 一分多钟），提前知道才好安排停机窗口。
- **依赖装不上会整体中止并回滚代码**。「依赖缺了但代码更新了」等于重启就崩，比升级失败更难收拾。
  装之前会留一份 `pip freeze` 快照到 `/www/backup/cenkor-admin/req-before-*.txt`，日志里会打出来。
- **前端构建失败只告警、不回滚**。那时后端与数据库已经生效，不该因为前端没跟上把整次升级推回去；
  脚本会还原旧 `dist`（避免半成品导致白屏），并提示手动执行 `bash scripts/build-frontends.sh`。
- **不会自动重启后端**，也**不会自动回滚数据库**。失败时只 `git reset --hard` 回代码，迁移需按备份恢复。
- **Docker 部署用不了**：镜像里没有 `.git`，面板会直接说明原因，并给出宿主机上该跑的命令。

> 为什么前端要单独重建：`dist` 是未跟踪的构建产物，`git pull` 根本不会动它。
> 少了这一步，升级后页面还是旧的 —— v0.7.1 改了升级页本身，就是这个坑。
> 同理，少了装依赖那步，新版本一旦引入新库，重启即 `ImportError`。
>
> 判定范围包含 `docs/`：landing-web 的 build 会先跑 `docs:sync` 把 `docs/` 生成到
> `public/docs-content/` 并重生成 `llms.txt`，漏掉它，改了文档线上文档中心不会变。

实现：`backend/src/cenkor_admin/apps/system/upgrade_service.py`。

### B-4. 跨大版本升级（0.6.x → 0.8.x 实测清单）

增量包只支持**相邻版本**（例如 `0.7.2 → 0.8.0`）。0.6.1 既没有 `--patch` 参数，
版本门禁也过不了，必须用全量核心包：

```bash
cd /www/wwwroot/admin
bash scripts/upgrade.sh --url "<核心包地址>" \
  --python /www/server/pyporject_evn/cenkor/bin/python3
```

> 0.8.0 及更早的 `upgrade.sh` 有五个坑（0.8.0 升级实测踩中）：
> 无 rsync 时用 `cp` 回退，把正在执行的 `scripts/upgrade.sh` 一起覆盖，bash 读到
> 截断内容报 `unexpected EOF while looking for matching '"'`；`pg_dump` 不在 PATH，
> 备份只生成 20 字节空文件；只读根目录 `.env`，连到不存在的 5433；宝塔托管下
> `restart-backend-host.sh` 退出 2，脚本直接中止；健康检查只看 200、不校验版本。
>
> 仓库最新脚本已修复：启动时先把自身复制到 `/tmp` 再执行；备份读 `backend/.env`
> 的 `DATABASE_URL`，自动探测 `/www/server/pgsql/bin/pg_dump`，空/无效备份直接中止；
> 无 rsync 时改用 tar 整包覆盖；宝塔托管时给出面板重启提示而不中止；
> 健康检查断言 `version == 目标版本`。

升级 0.6.x 这类自带旧脚本的版本时，建议先手动备份一次（新脚本也会自动备份）：

```bash
mkdir -p /www/backup/cenkor-admin
E=backend/.env
PGPASSWORD=$(grep -m1 '^POSTGRES_PASSWORD=' $E | cut -d= -f2-) \
  /www/server/pgsql/bin/pg_dump -h 127.0.0.1 -p 5432 \
  -U "$(grep -m1 '^POSTGRES_USER=' $E | cut -d= -f2-)" \
  "$(grep -m1 '^POSTGRES_DB=' $E | cut -d= -f2-)" \
  | gzip > /www/backup/cenkor-admin/pg_before_$(date +%Y%m%d_%H%M%S).sql.gz

gzip -t /www/backup/cenkor-admin/pg_before_*.sql.gz   # 能解压才算成功
```

预期现象：

- 未装 rsync 时脚本会提示改用 tar 覆盖。建议仍执行
  `apt-get update && apt-get install -y rsync`，否则旧版本已删除的文件会残留。
- 重启阶段若打印「检测到宝塔 Python 项目托管」，脚本**不会中止**：代码与迁移已生效。
  到面板「网站 → Python 项目 → 重启」，等 10~60 秒让宝塔自愈。
- 旧版本脚本不会补新增 `.env` 键。重启前对照新版 `.env.example` / `backend/.env.example`，
  把缺的补上（0.8.0 常见缺项：`BACKEND_HOST_PORT`、`HTTP_PORT`、`HTTPS_PORT`、
  `MARKET_HUB_URL`、SMTP 若干项）。

验证：

```bash
cat backend/src/cenkor_admin/VERSION       # 0.8.0
curl -s http://127.0.0.1:8002/api/health   # version 应为 0.8.0
```

### B-5. 升级后修正对外域名

`.env` 里的 `CORS_ORIGINS` / `PUBLIC_BASE_URL` / `FEISHU_REDIRECT_URI` 常残留
上一台服务器或 localhost，导致前台 canonical、图片公网地址、飞书回调和跨域白名单全指错。

```bash
# 只改这三行，自动备份，自动查找 backend/.env / .env / .env.prod
bash scripts/set-site-domain.sh \
  --public https://www.example.com \
  --admin  https://admin.example.com
```

不传 `--admin` 时与 `--public` 相同。`PUBLIC_BASE_URL` 要写**公网主站**域名，
不是后台域名。

> `set-site-domain.sh` 是 0.8.0 之后新增的仓库脚本，随下一版核心包发布。
> 当前版本没有它时，直接改 `backend/.env`：
>
> ```bash
> sed -i 's|^PUBLIC_BASE_URL=.*|PUBLIC_BASE_URL=https://www.example.com|' backend/.env
> sed -i 's|^CORS_ORIGINS=.*|CORS_ORIGINS=https://admin.example.com,https://www.example.com|' backend/.env
> sed -i 's|^FEISHU_REDIRECT_URI=.*|FEISHU_REDIRECT_URI=https://admin.example.com/auth/feishu/callback|' backend/.env
> ```

改完重启，访问前台确认 `<link rel="canonical">` 已经是新域名。

全新安装可以在 bootstrap 时直接预设，避免装完再改：

```bash
PUBLIC_BASE_URL=https://www.example.com \
ADMIN_BASE_URL=https://admin.example.com \
  bash scripts/bootstrap-fullstack.sh
```

### C. 手动升级（进阶）

```bash
# 1. 备份
bash scripts/backup.sh
# 2. 更新代码（git pull 或解压核心包覆盖，保留 .env）
# 3. 依赖
cd backend && pip install -r requirements.txt
# 4. 迁移（其实重启后端时 lifespan 会自动 upgrade heads）
PYTHONPATH=src alembic upgrade heads
# 5. 重启
bash scripts/restart-backend-host.sh
```

---

## 三、版本号从哪来？

- **单一来源**：`backend/src/cenkor_admin/VERSION` 文件。
- 后端 `__version__`、`config.APP_VERSION`、打包脚本 `package-core.sh`、镜像脚本 `build-multiarch.sh` 全部读它，不再各写各的。
- 可用环境变量 `APP_VERSION` 临时覆盖。

---

## 四、维护者发版流程

```bash
# 0. 抬版本号 + 更新中心声明文件 release.json（version / released_at / notes）
bash scripts/release.sh 0.2.0 --notes "修复 xxx；新增 yyy"
#    也可自动递增：bash scripts/release.sh patch | minor | major

# 1. 本地预检 —— 打 tag 前必跑（8 项，与 CI 门禁逐条对应）
bash scripts/preflight-release.sh
#    只改了后端、想快点：  bash scripts/preflight-release.sh --quick
#    红了的修复办法见 docs/release-gate.md §四

# 2. 提交并打 tag —— 推送 tag 即触发自动发版（见下）
git add -A && git commit -m "release: v0.2.0"
git tag v0.2.0 && git push --follow-tags

# 3. 打核心包（供裸机用户 --url/--tar 升级）
bash scripts/package-core.sh            # → release/cenkor-admin-core-0.2.0-*.tar.gz

# 4. 构建并推送多架构镜像到 GitHub 容器镜像库（ghcr.io，供 Docker 用户 pull）
#    先登录一次：echo $GITHUB_TOKEN | docker login ghcr.io -u likele001 --password-stdin
REGISTRY=ghcr.io/likele001 bash docker/fullstack/build-multiarch.sh --push

# 5. 把新的 release.json 部署到官方云（hub），并把核心包上传到 GitHub Release
#    —— spoke 实例即可在工作台检测到 v0.2.0
```

发版后别忘了同步更新后台「系统更新日志」置顶公告（工作台展示的就是它）。

### 自动发版（推荐）

仓库已配置 `.github/workflows/release.yml`：**只要 push 以 `v` 开头的 tag（如 `v0.2.0`），CI 会按下面的顺序自动完成**：

| 阶段 | 做什么 | 不过会怎样 |
|------|--------|-----------|
| **0. Gate** | **复用整个 `ci.yml`**：依赖一致性 / Lint / 类型 / 迁移图 / 迁移 / ORM 漂移 / 后端测试 / 前端双包构建 / lock 一致性 | **就地中止**，不打包、不推镜像、不建 Release |
| 1. Preflight | 校验 tag ↔ `VERSION` ↔ `release.json` 三者一致，notes 非空 | 中止 |
| 2. Core Package | `package-core.sh` 打核心包，上传为 Release 附件 | 中止 |
| 3. Docker | `build-multiarch.sh --push` 构建 amd64/arm64，推到 `ghcr.io/<你的用户名>` | 中止 |
| 4. GitHub Release | 用 `release.json` 的 notes 建 Release | — |

所以日常发版只需三条命令：

```bash
bash scripts/release.sh 0.2.0 --notes "修复 xxx；新增 yyy"
bash scripts/preflight-release.sh          # 本地先过一遍，省一轮 CI
git push && git push --tags
```

> **Gate 为什么要单列**：以前 release.yml 只看版本号对不对，不看代码质量。
> v0.7.0 首次打 tag 时 CI 的 ruff 检查已红，release 却照常打包推镜像 ——
> 靠人工发现后取消才拦住。详见 [**release-gate.md**](release-gate.md)。
>
> **被 Gate 拦住后**：修完代码**必须重打 tag**（gate 验的是 tag 指向的提交），
> 且要在 Release 建出来之前做。一旦已发布，改 tag 会导致版本与 tag 内容不一致，
> 此时应发新补丁版本。详见 [release-gate.md §4.3](release-gate.md)。

> 前置条件：仓库 Settings → Actions → General 里 Workflow permissions 选 **Read and write permissions**（GITHUB_TOKEN 需 `packages:write` / `contents:write` 推 ghcr 和建 Release，本文件顶部已声明）。首次推送的 ghcr 包默认私有，需在包设置里改为 Public，外部用户才能免登录 `docker pull`。

### 手动发版（不想用 / 暂不能用 CI 的备选）

GitHub 对 Actions 账号有付款验证要求（公开仓库本身免费，但需绑卡验证身份，可把消费上限设为 $0）。若账号被账单锁定或不想碰信用卡，可全程手动，效果与 CI 完全一致。

> ⚠️ **手动流程里没有 CI 帮你挡，`preflight-release.sh` 就是你唯一的闸。**
> 先跑它，全绿再打包推镜像，不要跳。

```bash
# 1. 抬版本（同自动流程）
bash scripts/release.sh 0.2.0 --notes "修复 xxx；新增 yyy"

# 2. 本地打核心包（不需要 GitHub 账号，纯本地操作）
bash scripts/package-core.sh        # → release/cenkor-admin-core-0.2.0-<date>.tar.gz

# 3. 本地构建多架构镜像并推送到 ghcr（只需 Docker，不占 Actions）
#    需先建一个带 write:packages 权限的 token（Fine-grained → Packages: Read/Write）
echo <token> | docker login ghcr.io -u likele001 --password-stdin
REGISTRY=ghcr.io/likele001 bash docker/fullstack/build-multiarch.sh --push

# 4. 上传核心包 + 建 Release：网页操作最稳
#    github.com/likele001/cenkor-admin/releases → Draft a new release
#    tag 选/输入 v0.2.0，把第 2 步的 tar.gz 拖进附件区，发布

# 5. 最后再推 tag（本地已有 v0.2.0 的话）
git push --tags
```

注意事项：

- 手动路径依赖本机有 Docker + buildx（arm64 交叉构建首次执行 `docker run --privileged --rm tonistiigi/binfmt --install all` 启用 QEMU）。
- 推 tag 仍会触发一次 Release 工作流；账号未解锁前它会秒失败，**不影响已手动完成的发版**，忽略即可。
- ghcr 首次推送的包默认私有：网页进入 ghcr.io/likele001/<包名> → Package settings → Change visibility → Public，否则用户 `docker pull` 会报 unauthorized。
- 账单修好后无需任何迁移：继续用 tag 自动发版即可，两条路径产物格式一致。

---

## 五、回滚

| 部署 | 回滚方式 |
|------|----------|
| **宿主机 / 宝塔（本机）** | 换回旧代码 + 恢复数据库备份，在宝塔面板重启 Python 项目 `cenkor` |
| Docker | `docker compose ... up -d` 指定旧镜像 tag |
| 裸机 | 用 `upgrade.sh` 打印的备份 `pg_*.sql.gz` 恢复数据库，再用旧核心包 `--tar` 重装并重启 |

数据库恢复示例：

```bash
gunzip -c /www/backup/cenkor-admin/pg_<STAMP>.sql.gz | \
  PGPASSWORD=<pwd> psql -h 127.0.0.1 -p 5432 -U cenkor -d cenkor
# 本机生产的 PostgreSQL 在宿主机 5432（不是容器 5433）
```

---

## 六、注意事项

- **迁移只前进**：核心发版的 alembic 迁移务必向后兼容或提供 downgrade；升级前一定先备份。
  迁移图的「公开链 / 闭源链 / 挂载点」规则与新增迁移顺序见 [migrations.md](migrations.md)。
- **不要手改 VERSION / release.json 不一致**：统一用 `scripts/release.sh`。
- **commerce / payment 随开源版交付**（v0.5.11 起）：`/store` 定价、订单、授权、分成均可用，无需额外授权码。
- 生产环境 `RELEASE_CHECK_ENABLED` 可按需关闭横幅检查。
