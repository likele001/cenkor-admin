#!/bin/bash
# =============================================================
# Cenkor Admin · 增量包应用（由 upgrade.sh --patch 调用）
#
# 流程：校验版本/哈希 → 备份数据库与代码 → 覆盖变更 → 删除废弃文件
#       → 追加新增环境变量键 → 依赖 → 迁移 → 重启 → 健康检查
#       任一步失败：自动还原代码与环境变量，并提示数据库回滚方式
#
# 用法：
#   bash scripts/apply-patch.sh <patch.tar.gz> [--dry-run] [--skip-backup] [--python <bin>] [--allow-git]
# =============================================================
set -Eeuo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info() { echo -e "${GREEN}▸${NC} $1"; }
warn() { echo -e "${YELLOW}⚠${NC} $1"; }
die()  { echo -e "${RED}✗${NC} $1" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PATCH=""; DRY_RUN=false; SKIP_BACKUP=false; PYBIN=""; ALLOW_GIT=false
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=true ;;
    --skip-backup) SKIP_BACKUP=true ;;
    --allow-git) ALLOW_GIT=true ;;
    --python) PYBIN="${2:-}"; shift ;;
    -h|--help) sed -n '2,16p' "$0"; exit 0 ;;
    -*) die "未知参数：$1" ;;
    *) PATCH="$1" ;;
  esac
  shift
done
[ -n "$PATCH" ] && [ -f "$PATCH" ] || die "增量包不存在：${PATCH:-<空>}"

if [ -z "$PYBIN" ]; then
  for c in /www/server/pyporject_evn/cenkor/bin/python3 "$(command -v python3 || true)"; do
    [ -x "$c" ] && { PYBIN="$c"; break; }
  done
fi
[ -n "$PYBIN" ] || die "未找到 python3，请用 --python 指定"

STAGE="$(mktemp -d)"
mkdir -p "$STAGE/.meta"
trap 'rm -rf "$STAGE"' EXIT

# 解压前先检查条目：不允许绝对路径或 ../，避免恶意条目先落盘
tar_safe() {
  tar -tzf "$1" | awk '
    /^\// || /(^|\/)\.\.(\/|$)/ { print "非法条目: " $0; bad=1 }
    END { exit bad ? 1 : 0 }
  '
}
tar_safe "$PATCH" || die "增量包含非法路径，已拒绝解压"
info "解压增量包…"
tar -xzf "$PATCH" -C "$STAGE"
PKGROOT=""
for d in "$STAGE"/*/; do
  [ -f "$d/manifest.json" ] && { PKGROOT="${d%/}"; break; }
done
[ -n "$PKGROOT" ] && [ -f "$PKGROOT/manifest.json" ] || die "增量包结构异常（缺 manifest.json）"

# git 工作区应用增量包会把文件变成"已修改"，之后 --git 的 ff-only pull 必失败。
# dry-run 不改动任何文件，放行（预演本来就该在 git 部署上可跑）。
if [ -d .git ] && [ "$ALLOW_GIT" = false ] && [ "$DRY_RUN" != true ]; then
  die "检测到 git 仓库：请用 bash scripts/upgrade.sh --git 升级；确需在当前工作区应用增量包，请加 --allow-git（会弄脏工作区）"
fi

eval "$(python3 - "$PKGROOT/manifest.json" <<'PY'
import json, shlex, sys
m = json.load(open(sys.argv[1], encoding='utf-8'))
def emit(k, v):
    print(f"{k}={shlex.quote(str(v))}")
emit("FROM_VER", m.get("from_version", ""))
emit("TO_VER", m.get("to_version", ""))
emit("NEEDS_PIP", "true" if m.get("needs_pip") else "false")
emit("DIST_ARCHIVE", m.get("frontend_dist_archive") or "")
emit("DELETES", "\n".join(m.get("deletes") or []))
env_new = m.get("env_new") or []
emit("ENV_NEW", "\n".join(f'{e.get("key")}={e.get("default","")}' for e in env_new))
emit("DOCS_CHANGED", "true" if m.get("docs_changed") else "false")
emit("LANDING_CHANGED", "true" if m.get("landing_changed") else "false")
emit("FILE_COUNT", len(m.get("files") or []))
PY
)"

CUR_VER="$(cat backend/src/cenkor_admin/VERSION 2>/dev/null | tr -d ' \r\n' || echo unknown)"
info "当前版本：$CUR_VER；增量包：$FROM_VER → $TO_VER"
[ "$CUR_VER" = "$FROM_VER" ] || die "版本不匹配：当前 $CUR_VER，增量包要求 $FROM_VER。请按顺序逐个应用，或改用全量核心包。"

# ---------- 校验路径与哈希 ----------
safe_path() {
  case "$1" in
    ""|/*|*..*) return 1 ;;
    # 1) .env.example / backend/.env.example 是 git 跟踪的模板（新增环境变量时必改），
    #    必须放行，且要排在下面的 .env* 拒绝规则之前，否则会被 *.env.* 误杀 → 增量包直接 die。
    *.env.example) return 0 ;;
    # 2) 其余 .env* 一律拦（含密钥的运行时配置）：原规则只列了 .env / .env.* /
    #    backend/.env / backend/.env.*，.env.prod 或 frontend/.env.local 这类路径能溜过去。
    .env|.env.*|*/.env|*/.env.*) return 1 ;;
    */uploads/*|backend/uploads/*|*/logs/*|backend/logs/*) return 1 ;;
  esac
  return 0
}

while IFS=$'\t' read -r sha mode path; do
  [ -n "${path:-}" ] || continue
  safe_path "$path" || die "增量包含非法路径：$path"
  src="$PKGROOT/files/$path"
  [ -e "$src" ] || [ -L "$src" ] || die "增量包缺文件：$path"
  if [ "$sha" != "symlink" ]; then
    actual="$(sha256sum "$src" | awk '{print $1}')"
    [ "$actual" = "$sha" ] || die "校验失败：$path"
  fi
done < "$PKGROOT/files.sha256"
info "文件校验通过（$FILE_COUNT 项）"

# 删除清单同样要过 safe_path：它是 rm -f 的直接输入，路径来自包内 manifest，
# 与 files.sha256 是两个来源，漏校验等于把「删哪个文件」的决定权交给了包。
# 放在 dry-run 之前，预演阶段就能拦下非法清单。
if [ -n "$DELETES" ]; then
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    safe_path "$path" || die "增量包删除清单含非法路径：$path"
  done <<< "$DELETES"
  info "删除清单校验通过（$(printf '%s\n' "$DELETES" | grep -c . || true) 项）"
fi

if [ "$DRY_RUN" = true ]; then
  echo -e "${GREEN}✓ dry-run：校验通过，未做任何修改${NC}"
  echo "  将覆盖 $FILE_COUNT 个文件，删除 $(printf '%s\n' "$DELETES" | grep -c . || true) 个文件"
  echo "  依赖变更：$NEEDS_PIP；前端整包：$([ -n "$DIST_ARCHIVE" ] && echo 有 || echo 无)"
  [ -z "$ENV_NEW" ] || echo "  新增环境变量：$(printf '%s\n' "$ENV_NEW" | cut -d= -f1 | paste -sd, -)"
  if [ "$DOCS_CHANGED" = true ] || [ "$LANDING_CHANGED" = true ]; then
    echo "  ⚠️ 含 docs/landing 变更：官网产物不在增量包内"
  fi
  exit 0
fi

STAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="${BACKUP_DIR:-/www/backup/cenkor-admin}"
mkdir -p "$BACKUP_DIR"
DB_DUMP=""
ENV_BAK=""
DIST_BAK=""

# 以 root 执行时，落盘文件必须归属 www，否则 www 身份 git pull 会 unable to unlink
OWNER=""
if [ "$(id -u)" = 0 ] && id www >/dev/null 2>&1; then OWNER="www"; fi
install_file() {
  local m="$1" s="$2" d="$3"
  if [ -n "$OWNER" ]; then install -o "$OWNER" -g "$OWNER" -m "$m" "$s" "$d"; else install -m "$m" "$s" "$d"; fi
}
ensure_dir() {
  local d="$1"
  [ -d "$d" ] && return 0
  local x="$d" top=""
  while [ ! -d "$x" ]; do top="$x"; x="$(dirname "$x")"; done
  mkdir -p "$d"
  if [ -n "$OWNER" ] && [ -n "$top" ]; then chown -R "$OWNER:$OWNER" "$top" 2>/dev/null || true; fi
}

# ---------- 数据库备份 ----------
if [ "$SKIP_BACKUP" = false ]; then
  DB_URL=""
  for f in backend/.env.prod backend/.env .env.prod .env; do
    [ -f "$f" ] && DB_URL="$(grep -m1 '^DATABASE_URL=' "$f" | cut -d= -f2- | tr -d '"' | sed 's/+asyncpg//' || true)" && [ -n "$DB_URL" ] && break
  done
  PGBIN="$(command -v pg_dump || true)"
  [ -n "$PGBIN" ] || PGBIN="/www/server/pgsql/bin/pg_dump"
  if [ -n "$DB_URL" ] && [ -x "$PGBIN" ]; then
    info "备份数据库 → $BACKUP_DIR/pg_${STAMP}.sql.gz"
    "$PGBIN" "$DB_URL" 2>/dev/null | gzip > "$BACKUP_DIR/pg_${STAMP}.sql.gz" || warn "数据库备份失败（可加 --skip-backup 忽略）"
    [ -s "$BACKUP_DIR/pg_${STAMP}.sql.gz" ] && DB_DUMP="$BACKUP_DIR/pg_${STAMP}.sql.gz"
  else
    warn "未找到 DATABASE_URL 或 pg_dump，跳过数据库备份"
  fi
fi

# ---------- 代码快照 ----------
SNAP="$BACKUP_DIR/code-before-${STAMP}.tar.gz"
NEW_FILES="$STAGE/.meta/new_files.txt"
: > "$NEW_FILES"
SNAP_LIST="$STAGE/.meta/snapshot.txt"
: > "$SNAP_LIST"
while IFS=$'\t' read -r sha mode path; do
  [ -n "${path:-}" ] || continue
  [ "$mode" = "dist-archive" ] && continue
  if [ -e "$ROOT/$path" ] || [ -L "$ROOT/$path" ]; then
    printf '%s\n' "$path" >> "$SNAP_LIST"
  else
    printf '%s\n' "$path" >> "$NEW_FILES"
  fi
done < "$PKGROOT/files.sha256"
if [ -n "$DELETES" ]; then
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    [ -e "$ROOT/$path" ] && printf '%s\n' "$path" >> "$SNAP_LIST"
  done <<< "$DELETES"
fi
if [ -s "$SNAP_LIST" ]; then
  info "快照现有代码 → $SNAP"
  tar -czf "$SNAP" -C "$ROOT" -T "$SNAP_LIST"
fi
if [ -f backend/.env ]; then
  ENV_BAK="$BACKUP_DIR/env-before-${STAMP}.bak"
  cp -a backend/.env "$ENV_BAK"
fi

APPLIED=false
rollback() {
  local code=$?
  set +e
  echo -e "${RED}✗ 应用失败（exit=$code），开始回滚代码…${NC}" >&2
  if [ "$APPLIED" = true ]; then
    if [ -f "$SNAP" ]; then tar -xpzf "$SNAP" -C "$ROOT" 2>/dev/null; fi
    if [ -s "$NEW_FILES" ]; then
      while IFS= read -r p; do [ -n "$p" ] && rm -f "$ROOT/$p"; done < "$NEW_FILES"
    fi
    if [ -n "$DIST_BAK" ] && [ -f "$DIST_BAK" ]; then
      rm -rf "$ROOT/frontend/admin-web/dist"
      tar xzf "$DIST_BAK" -C "$ROOT" 2>/dev/null
    fi
    if [ -n "$ENV_BAK" ] && [ -f "$ENV_BAK" ]; then cp -a "$ENV_BAK" backend/.env; fi
    echo "  代码已还原；如迁移已执行，数据库回滚：gunzip -c ${DB_DUMP:-<备份文件>} | psql \"\$DATABASE_URL\"" >&2
  fi
  exit "$code"
}
trap rollback ERR

# ---------- 覆盖变更文件 ----------
APPLIED=true
info "覆盖 $FILE_COUNT 个文件…"
while IFS=$'\t' read -r sha mode path; do
  [ -n "${path:-}" ] || continue
  src="$PKGROOT/files/$path"
  case "$mode" in
    dist-archive) continue ;;
    120000)
      ensure_dir "$(dirname "$ROOT/$path")"
      rm -f "$ROOT/$path"
      ln -sf "$(readlink "$src")" "$ROOT/$path"
      [ -n "$OWNER" ] && chown -h "$OWNER:$OWNER" "$ROOT/$path" || true
      ;;
    100755)
      ensure_dir "$(dirname "$ROOT/$path")"
      install_file 755 "$src" "$ROOT/$path"
      ;;
    *)
      ensure_dir "$(dirname "$ROOT/$path")"
      install_file 644 "$src" "$ROOT/$path"
      ;;
  esac
done < "$PKGROOT/files.sha256"

if [ -n "$DIST_ARCHIVE" ]; then
  tar_safe "$PKGROOT/$DIST_ARCHIVE" || die "前端 dist 包含非法路径，已拒绝解压"
  info "替换前端 dist…"
  if [ -d "$ROOT/frontend/admin-web/dist" ]; then
    DIST_BAK="$BACKUP_DIR/dist-before-${STAMP}.tar.gz"
    tar czf "$DIST_BAK" -C "$ROOT" frontend/admin-web/dist
  fi
  rm -rf "$ROOT/frontend/admin-web/dist"
  tar -xzf "$PKGROOT/$DIST_ARCHIVE" -C "$ROOT"
  if [ -n "$OWNER" ]; then chown -R "$OWNER:$OWNER" "$ROOT/frontend/admin-web/dist" 2>/dev/null || true; fi
fi

if [ -n "$DELETES" ]; then
  info "删除废弃文件…"
  while IFS= read -r path; do
    [ -n "$path" ] && rm -f "$ROOT/$path"
  done <<< "$DELETES"
fi

# ---------- 追加新增环境变量键 ----------
if [ -n "$ENV_NEW" ]; then
  if [ ! -f backend/.env ]; then
    warn "缺少 backend/.env，跳过新增环境变量键；请手动补充："
    printf '%s\n' "$ENV_NEW" | sed 's/^/  /'
  else
    info "补充新增环境变量键（不覆盖已有值）…"
    while IFS= read -r pair; do
      [ -n "$pair" ] || continue
      key="${pair%%=*}"
      [ -n "$key" ] || continue
      if grep -q "^${key}=" backend/.env; then
        continue
      fi
      printf '%s=%s\n' "$key" "${pair#*=}" >> backend/.env
      echo "  + ${key}"
    done <<< "$ENV_NEW"
  fi
fi

# ---------- 依赖 ----------
if [ "$NEEDS_PIP" = true ]; then
  info "安装依赖（requirements.txt 有变更）…"
  ( cd backend && "$PYBIN" -m pip install --disable-pip-version-check -q -r requirements.txt ) \
    || warn "依赖安装报错，请检查 pip 输出"
  "$PYBIN" -m pip check 2>&1 | head -5 || true
else
  info "依赖无变更，跳过 pip install"
fi

# ---------- 迁移 ----------
info "alembic upgrade heads …"
( cd backend && PYTHONPATH=src "$PYBIN" -m alembic upgrade heads ) || { echo -e "${RED}✗ 迁移失败${NC}" >&2; false; }

# ---------- 重启 ----------
RESTART_OK=false
if [ -x scripts/restart-backend-host.sh ]; then
  info "重启后端…"
  if bash scripts/restart-backend-host.sh; then
    RESTART_OK=true
  else
    warn "重启脚本未成功（宝塔托管项目通常会主动拒跑，需到面板点「重启」）"
  fi
else
  warn "未找到 scripts/restart-backend-host.sh，请手动重启后端"
fi

# ---------- 健康检查（必须确认进程跑的是新版本）----------
PORT="${BACKEND_HOST_PORT:-8002}"
info "健康检查 http://127.0.0.1:${PORT}/api/health …"
OK=false
HEALTH_VER=""
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
  BODY="$(curl -sf "http://127.0.0.1:${PORT}/api/health" 2>/dev/null || true)"
  if [ -n "$BODY" ]; then
    HEALTH_VER="$(printf '%s' "$BODY" | "$PYBIN" -c 'import json,sys;print(json.load(sys.stdin).get("version",""))' 2>/dev/null || true)"
    if [ -z "$HEALTH_VER" ]; then
      OK=true; break                     # 旧版健康接口没有 version 字段，退化为 HTTP 检查
    fi
    [ "$HEALTH_VER" = "$TO_VER" ] && { OK=true; break; }
  fi
  sleep 2
done

if [ "$OK" != true ]; then
  if [ "$RESTART_OK" != true ]; then
    # 文件与迁移已更新，只是进程还是旧的：这是宝塔托管下的正常中间态，不能回滚代码
    APPLIED=false
    trap - ERR
    die "代码与迁移已更新到 $TO_VER，但后端仍运行 ${HEALTH_VER:-旧版本/无响应}。请到宝塔面板「Python 项目 → cenkor → 重启」，然后执行：curl http://127.0.0.1:${PORT}/api/health"
  fi
  echo -e "${RED}✗ 健康检查失败：期望 $TO_VER，实际 ${HEALTH_VER:-无响应}${NC}" >&2
  false
fi

APPLIED=false
trap - ERR
curl -s "http://127.0.0.1:${PORT}/api/health" | head -c 200; echo
echo -e "${GREEN}✓ 增量升级完成：${FROM_VER} → ${TO_VER}${NC}"
echo "  代码快照：${SNAP}"
[ -n "$DB_DUMP" ] && echo "  数据库备份：${DB_DUMP}"
if [ "$DOCS_CHANGED" = true ] || [ "$LANDING_CHANGED" = true ]; then
  warn "本次含 docs/landing 变更：增量包不含官网产物，请执行 bash scripts/build-frontends.sh 或改用全量包"
fi
