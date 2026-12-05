#!/bin/bash
# =============================================================
# Cenkor Admin · 站点对外域名一键设置
#
# 安装后 .env 里常残留 localhost 或旧服务器域名，会导致：
#   - 前台 canonical / 绝对链接指向旧站
#   - 图片公网地址、飞书回调、跨域白名单失效
# 本脚本只改这三行，不动数据库和其它配置：
#   PUBLIC_BASE_URL       对外主站地址（公网访问 CMS 的域名）
#   CORS_ORIGINS          后台 + 主站的跨域白名单
#   FEISHU_REDIRECT_URI   飞书回调地址
#
# 用法：
#   bash scripts/set-site-domain.sh --public https://www.example.com
#   bash scripts/set-site-domain.sh --public https://www.example.com \
#        --admin https://admin.example.com
#   bash scripts/set-site-domain.sh --env backend/.env --public https://www.example.com
#
# 不传 --env 时，自动更新存在的 backend/.env、.env、.env.prod。
# 可重复执行；每次修改前备份为 <env>.bak-<时间戳>。
# =============================================================
set -euo pipefail

GREEN='\033[0;32m'; RED='\033[0;31m'; NC='\033[0m'
info() { echo -e "${GREEN}▸${NC} $1"; }
die()  { echo -e "${RED}✗${NC} $1" >&2; exit 1; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PUBLIC_URL=""; ADMIN_URL=""; ENV_FILE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --public) PUBLIC_URL="${2:-}"; shift ;;
    --admin)  ADMIN_URL="${2:-}"; shift ;;
    --env)    ENV_FILE="${2:-}"; shift ;;
    -h|--help) sed -n '2,24p' "$0"; exit 0 ;;
    *) die "未知参数：$1（--help 查看用法）" ;;
  esac
  shift
done

[ -n "$PUBLIC_URL" ] || die "必须指定 --public <对外主站地址>"
[ -n "$ADMIN_URL" ] || ADMIN_URL="$PUBLIC_URL"
case "$PUBLIC_URL" in http://*|https://*) ;; *) die "--public 必须以 http:// 或 https:// 开头" ;; esac
case "$ADMIN_URL"  in http://*|https://*) ;; *) die "--admin 必须以 http:// 或 https:// 开头"  ;; esac
PUBLIC_URL="${PUBLIC_URL%/}"
ADMIN_URL="${ADMIN_URL%/}"

if [ -n "$ENV_FILE" ]; then
  [ -f "$ENV_FILE" ] || die "env 文件不存在：$ENV_FILE"
  FILES="$ENV_FILE"
else
  FILES=""
  for f in backend/.env .env .env.prod; do
    [ -f "$f" ] && FILES="$FILES $f"
  done
  [ -n "$FILES" ] || die "未找到 backend/.env / .env / .env.prod"
fi

set_key() {
  local key="$1" val="$2" file="$3"
  if grep -qE "^${key}=" "$file"; then
    sed -i "s|^${key}=.*|${key}=${val}|" "$file"
  else
    printf '\n%s=%s\n' "$key" "$val" >> "$file"
  fi
}

for f in $FILES; do
  cp -a "$f" "$f.bak-$(date +%Y%m%d_%H%M%S)"
  set_key PUBLIC_BASE_URL       "$PUBLIC_URL" "$f"
  set_key CORS_ORIGINS          "$ADMIN_URL,$PUBLIC_URL" "$f"
  set_key FEISHU_REDIRECT_URI   "$ADMIN_URL/auth/feishu/callback" "$f"
  info "已更新 $f"
  grep -nE '^(PUBLIC_BASE_URL|CORS_ORIGINS|FEISHU_REDIRECT_URI)=' "$f" | sed 's/^/    /'
done

cat <<'EOF'

下一步重启后端使配置生效：
  宝塔：网站 → Python 项目 → 重启
  Docker：docker compose -f docker-compose.baota.yml up -d
  裸进程：bash scripts/restart-backend-host.sh
EOF
