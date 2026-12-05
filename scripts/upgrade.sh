#!/bin/bash
# =============================================================
# Cenkor Admin · 核心平台一键升级（裸机 / 宝塔 venv 部署）
#
# 三种取新代码方式：
#   bash scripts/upgrade.sh --git                 # 从开源仓库 git pull
#   bash scripts/upgrade.sh --tar <核心包.tar.gz>  # 用发版核心包覆盖
#   bash scripts/upgrade.sh --url <下载地址>        # 先下载核心包再覆盖
#   bash scripts/upgrade.sh --patch <增量包.tar.gz>  # 版本差量升级（推荐日常小版本）
#
# 增量包相关：
#   --dry-run       配合 --patch，只做版本/哈希校验，不改动任何文件
#   --allow-git     配合 --patch，允许在 git 工作区应用增量包（会弄脏工作区）
#
# 可选参数：
#   --skip-backup   跳过数据库备份（不建议；默认备份失败即中止）
#   --python <路径>  指定 venv python（默认自动探测 cenkor venv / python3）
#
# Docker 部署请勿用本脚本，改用：
#   docker compose -f docker-compose.baota.yml pull && \
#   docker compose -f docker-compose.baota.yml up -d   （启动会自动 alembic upgrade heads）
#
# 修复记录（0.8.0 实测）：
# - 启动时先把自身复制到 /tmp 再执行。全量包会覆盖 scripts/，若继续解释
#   被替换的文件，bash 会读到截断内容并报 `unexpected EOF while looking for matching '"'`。
# - 数据库备份优先读 backend/.env 的 DATABASE_URL，pg_dump 自动探测
#   /www/server/pgsql/bin；备份为空/无效直接中止（--skip-backup 可跳过）。
# - 无 rsync 时改用 tar 整包覆盖，不再只拷 backend/src 等少数目录。
# - 宝塔「Python 项目」托管时 restart-backend-host.sh 会退出 2：不再中止升级，
#   改为给出面板重启提示；健康检查在手动重启后再断言版本。
# =============================================================
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info() { echo -e "${GREEN}▸${NC} $1"; }
warn() { echo -e "${YELLOW}⚠${NC} $1"; }
die()  { echo -e "${RED}✗${NC} $1" >&2; exit 1; }

usage() {
  cat <<'EOF'
用法：bash scripts/upgrade.sh <方式> [选项]

方式（必选其一）：
  --git                  从开源仓库 git pull（要求工作区干净）
  --tar <核心包.tar.gz>   用发版核心包覆盖
  --url <下载地址>        先下载核心包再覆盖
  --patch <增量包.tar.gz>  版本差量升级（推荐日常小版本）

增量包选项：
  --dry-run              配合 --patch，只做版本/哈希校验，不改动文件
  --allow-git            配合 --patch，允许在 git 工作区应用增量包

通用选项：
  --skip-backup          跳过数据库备份（不建议）
  --python <路径>         指定 venv python
  -h, --help             显示本帮助

Docker 部署请勿用本脚本，改用 docker compose ... pull && up -d。
EOF
}

# ---------- 0. 自迁到 /tmp：避免全量包覆盖正在执行的脚本 ----------
if [ -z "${CENKOR_UPGRADE_RELOCATED:-}" ]; then
  _self="$(readlink -f "$0" 2>/dev/null || printf '%s' "$0")"
  _tmp="$(mktemp /tmp/cenkor-upgrade.XXXXXX.sh)"
  cp "$_self" "$_tmp"
  chmod +x "$_tmp"
  export CENKOR_UPGRADE_RELOCATED=1
  export CENKOR_UPGRADE_ROOT="$(cd "$(dirname "$_self")/.." && pwd)"
  export CENKOR_UPGRADE_TMP="$_tmp"
  exec bash "$_tmp" "$@"
fi
trap 'if [ -n "${CENKOR_UPGRADE_TMP:-}" ]; then rm -f "$CENKOR_UPGRADE_TMP"; fi' EXIT

ROOT="${CENKOR_UPGRADE_ROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
cd "$ROOT"

OWNER=""
if [ "$(id -u)" = 0 ] && id www >/dev/null 2>&1; then OWNER="www"; fi

MODE=""; TAR=""; URL=""; PATCH=""; DRY_RUN=false; ALLOW_GIT=false; SKIP_BACKUP=false; PYBIN=""
while [ $# -gt 0 ]; do
  case "$1" in
    --git) MODE="git" ;;
    --tar) MODE="tar"; TAR="${2:-}"; shift ;;
    --url) MODE="url"; URL="${2:-}"; shift ;;
    --patch) MODE="patch"; PATCH="${2:-}"; shift ;;
    --dry-run) DRY_RUN=true ;;
    --allow-git) ALLOW_GIT=true ;;
    --skip-backup) SKIP_BACKUP=true ;;
    --python) PYBIN="${2:-}"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数：$1（用 --help 查看用法）" ;;
  esac
  shift
done
[ -n "$MODE" ] || die "必须指定升级方式：--git / --tar <file> / --url <url> / --patch <file>"

# 宝塔/宿主机部署的真实配置在 backend/.env，根目录通常没有 .env
ENV_FILE=""
for f in backend/.env.prod backend/.env .env.prod .env; do
  if [ -f "$f" ]; then ENV_FILE="$f"; break; fi
done
env_val() {
  if [ -n "$ENV_FILE" ]; then
    grep -E "^${1}=" "$ENV_FILE" 2>/dev/null | head -1 | cut -d= -f2- | sed 's/\r$//' || true
  fi
}

# 探测 venv python
if [ -z "$PYBIN" ]; then
  for c in /www/server/pyporject_evn/cenkor/bin/python3 "$(command -v python3 || true)"; do
    [ -x "$c" ] && { PYBIN="$c"; break; }
  done
fi
[ -n "$PYBIN" ] || die "未找到可用的 python3，请用 --python 指定"
info "使用 Python：$PYBIN"
[ -n "$ENV_FILE" ] || warn "未找到 .env / backend/.env，数据库备份只能依赖显式环境变量"

# 增量包：交给 apply-patch.sh（内部有独立的版本/哈希校验、备份与自动回滚）
if [ "$MODE" = "patch" ]; then
  [ -n "$PATCH" ] || die "请指定增量包：--patch <file>"
  PATCH_ARGS=("$PATCH" "--python" "$PYBIN")
  [ "$DRY_RUN" = true ] && PATCH_ARGS+=("--dry-run")
  [ "$ALLOW_GIT" = true ] && PATCH_ARGS+=("--allow-git")
  [ "$SKIP_BACKUP" = true ] && PATCH_ARGS+=("--skip-backup")
  # exec 不会触发 EXIT trap，先把自迁副本删掉，否则每次 --patch 都在 /tmp 留一份
  [ -n "${CENKOR_UPGRADE_TMP:-}" ] && rm -f "$CENKOR_UPGRADE_TMP"
  exec bash "$ROOT/scripts/apply-patch.sh" "${PATCH_ARGS[@]}"
fi

BACKUP_DIR="${BACKUP_DIR:-/www/backup/cenkor-admin}"
STAMP="$(date +%Y%m%d_%H%M%S)"
OLD_VERSION="$( { [ -f backend/src/cenkor_admin/VERSION ] && tr -d ' \r\n' < backend/src/cenkor_admin/VERSION; } 2>/dev/null || echo unknown )"
info "当前版本：$OLD_VERSION"

# pg_dump 输出以这段注释开头；只判断文件非空不够（失败的 pg_dump + gzip 也有 20 字节）
valid_dump() {
  local f="$1" head
  [ -s "$f" ] || return 1
  gzip -t "$f" 2>/dev/null || return 1
  head="$(gzip -dc "$f" 2>/dev/null | head -c 400 || true)"
  printf '%s' "$head" | grep -q 'PostgreSQL database dump'
}

# ---------- 1. 备份数据库 ----------
DB_DUMP=""
if [ "$SKIP_BACKUP" = true ]; then
  warn "已跳过数据库备份（--skip-backup）"
else
  mkdir -p "$BACKUP_DIR"
  DB_DUMP="$BACKUP_DIR/pg_${STAMP}.sql.gz"
  DB_URL="$(env_val DATABASE_URL | tr -d '"' | sed 's/+asyncpg//')"
  DB_USER="$(env_val POSTGRES_USER)"; DB_USER="${DB_USER:-cenkor}"
  DB_NAME="$(env_val POSTGRES_DB)";   DB_NAME="${DB_NAME:-cenkor}"
  DB_PASS="$(env_val POSTGRES_PASSWORD)"
  DB_PORT="$(env_val POSTGRES_PORT)"
  [ -n "$DB_PORT" ] || DB_PORT="$(env_val DB_HOST_PORT)"
  DB_PORT="${DB_PORT:-5432}"
  PGBIN="$(command -v pg_dump || true)"
  [ -n "$PGBIN" ] || PGBIN="/www/server/pgsql/bin/pg_dump"

  info "备份 PostgreSQL → $DB_DUMP"
  dump_ok=false
  # Docker 部署优先容器内 pg_dump。先整段取回再判断，避免 pipefail 下 grep -q 提前
  # 退出让 docker 吃 SIGPIPE，导致明明有容器却回退到宿主机 pg_dump。
  DOCKER_NAMES="$(docker ps --format '{{.Names}}' 2>/dev/null || true)"
  case "$DOCKER_NAMES" in
    *cenkor-postgres*)
      if docker exec -i cenkor-postgres pg_dump -U "$DB_USER" "$DB_NAME" 2>/dev/null | gzip > "$DB_DUMP" \
         && valid_dump "$DB_DUMP"; then
        dump_ok=true
      fi
      ;;
  esac
  if [ "$dump_ok" = false ]; then
    if [ -n "$DB_URL" ] && [ -x "$PGBIN" ]; then
      "$PGBIN" "$DB_URL" 2>/dev/null | gzip > "$DB_DUMP" || true
      if valid_dump "$DB_DUMP"; then dump_ok=true; fi
    elif [ -x "$PGBIN" ]; then
      PGPASSWORD="$DB_PASS" "$PGBIN" -h 127.0.0.1 -p "$DB_PORT" -U "$DB_USER" "$DB_NAME" 2>/dev/null \
        | gzip > "$DB_DUMP" || true
      if valid_dump "$DB_DUMP"; then dump_ok=true; fi
    fi
  fi
  if [ "$dump_ok" = false ]; then
    rm -f "$DB_DUMP"
    DB_DUMP=""
    die "数据库备份失败，已中止升级（避免无备份直接迁移）。
  排查：pg_dump=${PGBIN}；env=${ENV_FILE:-未找到}；确认 DATABASE_URL 是否配置。
  确认无需备份时可加 --skip-backup 重试。"
  fi
  info "数据库备份完成并已校验 gzip"
fi

# ---------- 2. 取新代码 ----------
if [ "$MODE" = "git" ]; then
  [ -d .git ] || die "当前目录不是 git 仓库，无法 --git 升级"
  if ! git diff --quiet || ! git diff --cached --quiet; then
    die "工作区有未提交改动，--git 的 ff-only pull 会失败。请先提交/还原改动，或改用全量包（--tar/--url）。"
  fi
  info "git fetch + pull（fast-forward）…"
  git fetch --all --tags
  git pull --ff-only || die "git pull 失败（有本地改动或分叉），请手动处理后重试"
else
  [ "$MODE" = "tar" ] && SRC="$TAR" || SRC=""
  if [ "$MODE" = "url" ]; then
    SRC="/tmp/cenkor-core-${STAMP}.tar.gz"
    info "下载核心包 → $SRC"
    curl -fL --retry 3 -o "$SRC" "$URL" || die "下载失败：$URL"
  fi
  [ -n "$SRC" ] && [ -f "$SRC" ] || die "核心包不存在：${SRC:-<空>}"
  STAGE="$(mktemp -d)"
  info "解压核心包到 $STAGE …"
  tar -xzf "$SRC" -C "$STAGE"
  # 核心包顶层是 cenkor-admin-core-<ver>-<date>/，自动定位
  PKGROOT="$(find "$STAGE" -maxdepth 1 -mindepth 1 -type d -print -quit)"
  [ -n "$PKGROOT" ] && [ -d "$PKGROOT/backend" ] || die "核心包结构异常（未找到 backend/）"
  info "覆盖代码（保留 .env / uploads / logs / var / node_modules）…"
  if command -v rsync >/dev/null 2>&1; then
    # --delete 会删除目标端源包没有的一切，因此必须显式保护运行期数据与 git 元数据：
    # .git（否则 --url 升级会直接抹掉仓库历史）、var（磁盘主题）、uploads、release 等。
    rsync -a --delete \
      --exclude='.git' \
      --exclude='.env' --exclude='.env.prod' --exclude='.env.local' \
      --exclude='backend/.env' --exclude='backend/.env.prod' --exclude='backend/.env.bak-*' \
      --exclude='backend/src/uploads' --exclude='backend/uploads' --exclude='uploads' \
      --exclude='backend/logs' --exclude='var' \
      --exclude='release' --exclude='www' --exclude='.mimocode' --exclude='/*.zip' \
      --exclude='node_modules' --exclude='__pycache__' \
      "$PKGROOT/" "$ROOT/"
  else
    warn "未找到 rsync，改用 tar 整包覆盖（只覆盖不删除，旧版已移除的文件会残留）"
    warn "建议先安装：apt-get update && apt-get install -y rsync"
    tar -C "$PKGROOT" \
      --exclude='./.git' \
      --exclude='./.env' --exclude='./.env.prod' --exclude='./.env.local' \
      --exclude='./backend/.env' --exclude='./backend/.env.prod' --exclude='./backend/.env.bak-*' \
      --exclude='./backend/src/uploads' --exclude='./backend/uploads' --exclude='./uploads' \
      --exclude='./backend/logs' --exclude='./var' \
      --exclude='node_modules' --exclude='__pycache__' \
      -cf - . | tar -C "$ROOT" -xf -
  fi
  rm -rf "$STAGE"
fi

NEW_VERSION="$( { [ -f backend/src/cenkor_admin/VERSION ] && tr -d ' \r\n' < backend/src/cenkor_admin/VERSION; } 2>/dev/null || echo unknown )"
info "新版本：$NEW_VERSION"

# 日志目录必须存在且属主可写，否则 uvicorn --log-config 里的 FileHandler 会启动即失败
mkdir -p backend/logs
if [ -n "$OWNER" ]; then chown -R "$OWNER:$OWNER" backend/logs 2>/dev/null || true; fi

# ---------- 3. 安装 / 更新 Python 依赖 ----------
info "pip install -r backend/requirements.txt …"
# 升级前留一份依赖快照：出问题时能原样回滚，也便于对比漂移
mkdir -p "$BACKUP_DIR"
REQ_SNAPSHOT="$BACKUP_DIR/req-before-${STAMP}.txt"
"$PYBIN" -m pip freeze > "$REQ_SNAPSHOT" 2>/dev/null && info "依赖快照 → $REQ_SNAPSHOT" || warn "依赖快照写入失败"
( cd backend && "$PYBIN" -m pip install --disable-pip-version-check -q -r requirements.txt ) \
  || warn "依赖安装报错，若为已满足依赖可忽略"

# pip 遇到声明互相矛盾时不报错，只挑一个能装上的组合；装完对账才看得出来。
# 2026-11-03 的教训：生产 aiobotocore 长期停在 2.5.0（钉死 botocore 1.29.x），
# 与 boto3>=1.34 冲突已久，全程零告警，直到手工跑 pip check 才暴露。
info "依赖一致性检查（pip check）…"
PIP_CHECK_OUT="$("$PYBIN" -m pip check 2>&1 || true)"
if printf '%s' "$PIP_CHECK_OUT" | grep -q "No broken requirements found"; then
  echo "  ✓ 依赖自洽"
else
  warn "依赖存在冲突（不阻断升级，但这是版本漂移信号）："
  printf '%s\n' "$PIP_CHECK_OUT" | sed 's/^/    /'
  warn "回滚依赖：$PYBIN -m pip install -r \"$REQ_SNAPSHOT\""
fi

# ---------- 4. 数据库迁移（启动也会自动跑，这里提前跑以便暴露错误）----------
info "alembic upgrade heads …"
( cd backend && PYTHONPATH=src "$PYBIN" -m alembic upgrade heads ) \
  || die "迁移失败！数据库可能需回滚：${DB_DUMP:-（本次未备份，请用 --skip-backup 前的旧备份）}"

# ---------- 5. 重启后端 ----------
BAOTA_MANAGED=false
if [ -x scripts/restart-backend-host.sh ]; then
  info "重启后端（uvicorn）…"
  RC=0
  bash scripts/restart-backend-host.sh || RC=$?
  if [ "$RC" -eq 2 ]; then
    BAOTA_MANAGED=true
    warn "检测到宝塔「Python 项目」正在托管后端，脚本未自动重启（代码与迁移已生效）"
    warn "请到面板「网站 → Python 项目 → 重启」，或执行："
    warn "  kill \$(cat /www/server/python_project/vhost/pids/*.pid)   # 不要手动拉起，等宝塔 10~60s 自愈"
  elif [ "$RC" -ne 0 ]; then
    die "重启失败（退出码 $RC），请查看后端日志；必要时用备份回滚"
  fi
else
  warn "未找到 scripts/restart-backend-host.sh，请手动重启后端进程"
fi

# ---------- 6. 健康检查（断言 version == 新版本）----------
PORT="${BACKEND_HOST_PORT:-$(env_val BACKEND_PORT)}"
PORT="${PORT:-8002}"
info "健康检查 http://127.0.0.1:${PORT}/api/health …"

health_version() {
  curl -sf "http://127.0.0.1:${PORT}/api/health" 2>/dev/null \
    | sed -n 's/.*"version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' || true
}

if [ "$BAOTA_MANAGED" = true ]; then
  warn "宝塔托管未重启，跳过版本断言（当前运行：$(health_version)）"
  echo "  重启后执行以下命令确认："
  echo "    curl -s http://127.0.0.1:${PORT}/api/health   # version 应为 ${NEW_VERSION}"
  if [ -n "$DB_DUMP" ]; then echo "  数据库备份：$DB_DUMP"; fi
  echo -e "${GREEN}✓ 代码与迁移已完成：${OLD_VERSION} → ${NEW_VERSION}${NC}"
  exit 0
fi

ok=false
for _ in {1..30}; do
  if [ "$(health_version)" = "$NEW_VERSION" ]; then ok=true; break; fi
  sleep 2
done

if [ "$ok" = true ]; then
  echo -e "${GREEN}✓ 升级完成：${OLD_VERSION} → ${NEW_VERSION}${NC}"
  if [ -n "$DB_DUMP" ]; then echo "  备份：$DB_DUMP"; fi
  echo "  回滚：恢复备份后用旧核心包 --tar 重装并重启"
else
  die "健康检查未通过：${PORT}/api/health 未返回 version=${NEW_VERSION}。请查看后端日志，必要时回滚备份"
fi
