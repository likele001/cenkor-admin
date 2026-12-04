#!/bin/bash
# =============================================================
# Cenkor Admin · 核心平台增量包（差量包）打包
#
# 用法：
#   bash scripts/package-patch.sh <from-ref> <to-ref>
#   bash scripts/package-patch.sh v0.7.1 v0.7.2
#   bash scripts/package-patch.sh v0.7.1 HEAD --skip-frontend
#
# 产出：release/cenkor-admin-patch-<from>-to-<to>-<date>.tar.gz
#
# 包内容：
#   manifest.json   版本、文件 sha256、删除清单、依赖/前端/环境变量变更
#   files.sha256    供应用端逐文件校验
#   files/          仅变更/新增的文件（含新增迁移）
#   delete.txt      本版删除的文件
#   PATCH.md        应用说明
#
# 约定：
#   - 以 git 跟踪清单为准，未跟踪文件不会进包（apps 静态产物除外，见前端段）
#   - 前端有改动时，必须先把工作区切到 <to-ref> 并构建好 admin-web/dist，
#     包内以 dist.tar.gz 整体交付，应用端整目录替换，避免 hash 资源残留
#   - 不包含 .env；新增的环境变量键写入 manifest，由应用端追加
# =============================================================
set -euo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; NC='\033[0m'
info() { echo -e "${GREEN}▸${NC} $1"; }
warn() { echo -e "${YELLOW}⚠${NC} $1"; }
die()  { echo -e "${RED}✗${NC} $1" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

FROM=""; TO=""; SKIP_FRONTEND=false
for arg in "$@"; do
  case "$arg" in
    --skip-frontend) SKIP_FRONTEND=true ;;
    -h|--help) sed -n '2,28p' "$0"; exit 0 ;;
    -*) die "未知参数：$arg" ;;
    *) if [ -z "$FROM" ]; then FROM="$arg"; elif [ -z "$TO" ]; then TO="$arg"; else die "参数过多：$arg"; fi ;;
  esac
done
[ -n "$FROM" ] && [ -n "$TO" ] || die "用法：bash scripts/package-patch.sh <from-ref> <to-ref>"

git rev-parse --verify "${FROM}^{commit}" >/dev/null 2>&1 || die "from-ref 不存在：$FROM"
git rev-parse --verify "${TO}^{commit}" >/dev/null 2>&1 || die "to-ref 不存在：$TO"

FROM_VER="$(git show "${FROM}:backend/src/cenkor_admin/VERSION" 2>/dev/null | tr -d ' \r\n')"
TO_VER="$(git show "${TO}:backend/src/cenkor_admin/VERSION" 2>/dev/null | tr -d ' \r\n')"
[ -n "$FROM_VER" ] && [ -n "$TO_VER" ] || die "无法从 ref 读取 VERSION 文件"
[ "$FROM_VER" != "$TO_VER" ] || die "from 与 to 版本相同（$TO_VER），无需增量包"
LOWEST="$(printf '%s\n%s\n' "$FROM_VER" "$TO_VER" | sort -V | head -1)"
[ "$LOWEST" = "$FROM_VER" ] || die "to 版本($TO_VER)必须大于 from 版本($FROM_VER)"

FROM_SHA="$(git rev-parse --short "${FROM}^{commit}")"
TO_SHA="$(git rev-parse --short "${TO}^{commit}")"
DATE="$(date +%Y%m%d)"
PKG_NAME="cenkor-admin-patch-${FROM_VER}-to-${TO_VER}-${DATE}"
RELEASE_DIR="$ROOT/release"
STAGE="$(mktemp -d)"
PKG="$STAGE/$PKG_NAME"
mkdir -p "$PKG/files" "$STAGE/.meta"
trap 'rm -rf "$STAGE"' EXIT

info "生成差量清单：$FROM ($FROM_VER) → $TO ($TO_VER)"
DIFF_LIST="$STAGE/.meta/diff.tsv"
git -c core.quotePath=false diff --name-status --no-renames "$FROM" "$TO" > "$DIFF_LIST"
[ -s "$DIFF_LIST" ] || die "两个版本之间没有文件差异"

CHANGED_COUNT=0; DELETED_COUNT=0
: > "$PKG/files.sha256"
: > "$PKG/delete.txt"
FRONTEND_CHANGED=false
DOCS_CHANGED=false
LANDING_CHANGED=false
NEEDS_PIP=false

while IFS=$'\t' read -r status path; do
  case "$status" in
    D)
      printf '%s\n' "$path" >> "$PKG/delete.txt"
      DELETED_COUNT=$((DELETED_COUNT + 1))
      continue
      ;;
    A|M|T|C)
      ;;
    *)
      warn "跳过未知状态 $status：$path"
      continue
      ;;
  esac

  case "$path" in
    backend/requirements.txt|backend/pyproject.toml) NEEDS_PIP=true ;;
  esac
  case "$path" in
    frontend/admin-web/*) FRONTEND_CHANGED=true ;;
    frontend/landing*)    LANDING_CHANGED=true ;;
    docs/*)               DOCS_CHANGED=true ;;
  esac

  MODE="$(git ls-tree "$TO" -- "$path" | awk '{print $1}' | head -1)"
  MODE="${MODE:-100644}"
  DEST="$PKG/files/$path"
  mkdir -p "$(dirname "$DEST")"
  if [ "$MODE" = "120000" ]; then
    ln -sf "$(git show "${TO}:${path}")" "$DEST"
    SHA="symlink"
  else
    git show "${TO}:${path}" > "$DEST"
    if [ "$MODE" = "100755" ]; then chmod 755 "$DEST"; else chmod 644 "$DEST"; fi
    SHA="$(sha256sum "$DEST" | awk '{print $1}')"
  fi
  printf '%s\t%s\t%s\n' "$SHA" "$MODE" "$path" >> "$PKG/files.sha256"
  CHANGED_COUNT=$((CHANGED_COUNT + 1))
done < "$DIFF_LIST"

info "变更 $CHANGED_COUNT 个文件，删除 $DELETED_COUNT 个文件"

# ---------- 前端产物：有改动时整体交付 dist ----------
FRONTEND_DIST_ARCHIVE=""
if [ "$FRONTEND_CHANGED" = true ] && [ "$SKIP_FRONTEND" = false ]; then
  WORKTREE_VER="$(cat backend/src/cenkor_admin/VERSION 2>/dev/null | tr -d ' \r\n' || true)"
  [ "$WORKTREE_VER" = "$TO_VER" ] || die "前端有改动：请先 git checkout $TO 并构建 frontend/admin-web/dist（当前工作区版本：${WORKTREE_VER:-未知}）"
  [ -d frontend/admin-web/dist ] || die "缺少 frontend/admin-web/dist，请先在 $TO 上执行 npm run build"
  info "打包前端 dist（整目录替换）…"
  tar czf "$PKG/files/frontend/admin-web/dist.tar.gz" -C "$ROOT" frontend/admin-web/dist
  DSHA="$(sha256sum "$PKG/files/frontend/admin-web/dist.tar.gz" | awk '{print $1}')"
  printf '%s\t%s\t%s\n' "$DSHA" "dist-archive" "frontend/admin-web/dist.tar.gz" >> "$PKG/files.sha256"
  FRONTEND_DIST_ARCHIVE="files/frontend/admin-web/dist.tar.gz"
elif [ "$FRONTEND_CHANGED" = true ]; then
  warn "前端有改动，但指定了 --skip-frontend：应用端不会更新页面，请自行重建 dist"
fi

# ---------- 新增环境变量键 ----------
env_keys() {
  # $1=ref  $2=模板路径
  git show "$1:$2" 2>/dev/null | sed -nE 's/^([A-Z_][A-Z0-9_]*)=.*/\1/p' || true
}
: > "$STAGE/.meta/env_new.tsv"
for tpl in .env.example backend/.env.example; do
  FROM_KEYS="$STAGE/.meta/keys_from.txt"; TO_KEYS="$STAGE/.meta/keys_to.txt"
  env_keys "$FROM" "$tpl" | sort -u > "$FROM_KEYS"
  env_keys "$TO" "$tpl" | sort -u > "$TO_KEYS"
  while IFS= read -r key; do
    [ -n "$key" ] || continue
    value="$(git show "${TO}:${tpl}" 2>/dev/null | grep -m1 "^${key}=" | cut -d= -f2- || true)"
    printf '%s\t%s\t%s\n' "$tpl" "$key" "$value" >> "$STAGE/.meta/env_new.tsv"
  done < <(comm -13 "$FROM_KEYS" "$TO_KEYS")
done
ENV_NEW_COUNT="$(wc -l < "$STAGE/.meta/env_new.tsv" | tr -d ' ')"
[ "$ENV_NEW_COUNT" = "0" ] || info "新增环境变量键 $ENV_NEW_COUNT 个（应用端只补缺失键，不覆盖已有值）"

# ---------- manifest.json ----------
python3 - "$PKG/manifest.json" "$PKG/files.sha256" "$PKG/delete.txt" "$STAGE/.meta/env_new.tsv" \
  "$FROM_VER" "$TO_VER" "$FROM_SHA" "$TO_SHA" "$NEEDS_PIP" "$FRONTEND_CHANGED" "$FRONTEND_DIST_ARCHIVE" \
  "$DOCS_CHANGED" "$LANDING_CHANGED" <<'PY'
import json, sys

(out, sha_file, del_file, env_file, fv, tv, fs, ts,
 needs_pip, fe, fe_archive, docs_changed, landing_changed) = sys.argv[1:14]
files = []
for line in open(sha_file, encoding='utf-8'):
    line = line.rstrip('\n')
    if not line:
        continue
    sha, mode, path = line.split('\t', 2)
    files.append({"path": path, "sha256": sha, "mode": mode})
deletes = [l.strip() for l in open(del_file, encoding='utf-8') if l.strip()]
env_new = []
for line in open(env_file, encoding='utf-8'):
    line = line.rstrip('\n')
    if not line:
        continue
    tpl, key, default = line.split('\t', 2)
    env_new.append({"template": tpl, "key": key, "default": default})
manifest = {
    "kind": "core-patch",
    "from_version": fv,
    "from_commit": fs,
    "to_version": tv,
    "to_commit": ts,
    "files": files,
    "deletes": deletes,
    "needs_pip": needs_pip == "true",
    "frontend_changed": fe == "true",
    "frontend_dist_archive": fe_archive or None,
    "docs_changed": docs_changed == "true",
    "landing_changed": landing_changed == "true",
    "env_new": env_new,
}
json.dump(manifest, open(out, 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print(f"manifest: {len(files)} 个文件, {len(deletes)} 个删除, {len(env_new)} 个新环境变量键")
PY

cat > "$PKG/PATCH.md" <<EOF
# Cenkor Admin 增量包 ${FROM_VER} → ${TO_VER}

生成时间：$(date -Iseconds)  
基线：\`${FROM}\` (${FROM_SHA})  
目标：\`${TO}\` (${TO_SHA})

## 应用

\`\`\`bash
bash scripts/upgrade.sh --patch /path/to/${PKG_NAME}.tar.gz
# 只预演、不改动：
bash scripts/upgrade.sh --patch /path/to/${PKG_NAME}.tar.gz --dry-run
\`\`\`

应用端会校验当前版本必须等于 \`${FROM_VER}\`，不匹配会拒绝（避免跨版错乱）。
如需跨多个版本，请按顺序逐个应用，或改用全量核心包。

## 包含

- 变更/新增文件：${CHANGED_COUNT} 个
- 删除文件：${DELETED_COUNT} 个
- Python 依赖变更：$([ "$NEEDS_PIP" = true ] && echo 是 || echo 否)
- 前端 dist 整体替换：$([ -n "$FRONTEND_DIST_ARCHIVE" ] && echo 是 || echo 否)
- 新增环境变量键：${ENV_NEW_COUNT} 个（只追加缺失键）

## 不含

- \`.env\`、\`uploads\`、\`logs\`、\`var/\`、用户自定义主题
- 未跟踪文件（闭源应用产物等）
- 官网 landing 产物（\`frontend/landing*\` 有变更时请用全量包，或在服务器执行 \`bash scripts/build-frontends.sh\`）
EOF

if [ "$DOCS_CHANGED" = true ] || [ "$LANDING_CHANGED" = true ]; then
  cat >> "$PKG/PATCH.md" <<'EOF'

> ⚠️ 本次包含 `docs/` 或 `frontend/landing*` 变更。增量包不携带官网 landing 构建产物，
> 应用后官网/文档中心仍是旧版；需要更新请改用全量核心包，或在服务器执行
> `bash scripts/build-frontends.sh`。
EOF
fi

mkdir -p "$RELEASE_DIR"
ARCHIVE="$RELEASE_DIR/${PKG_NAME}.tar.gz"
info "压缩 ${ARCHIVE} …"
tar czf "$ARCHIVE" -C "$STAGE" "$PKG_NAME"
SIZE="$(du -h "$ARCHIVE" | awk '{print $1}')"
echo -e "${GREEN}✓ 增量包完成：${ARCHIVE} (${SIZE})${NC}"
echo "  变更 ${CHANGED_COUNT} / 删除 ${DELETED_COUNT} / 依赖 $([ "$NEEDS_PIP" = true ] && echo 有 || echo 无) / 前端 $([ -n "$FRONTEND_DIST_ARCHIVE" ] && echo 有 || echo 无)"
