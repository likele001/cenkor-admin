#!/bin/bash
# =============================================================
# Cenkor Admin · 生成宝塔面板版 backend/.env
#
# 适用：宿主机 + 宝塔（PostgreSQL / Redis / MinIO 都是面板或宿主机原生服务）
# 不适用：Docker Compose 部署（那条路径用 scripts/gen-secrets.sh + .env.prod）
#
# 用法：
#   bash scripts/gen-panel-env.sh                 # 生成 backend/.env
#   bash scripts/gen-panel-env.sh --force         # 已存在时覆盖
#   ADMIN_DOMAIN=admin.example.com PORTAL_DOMAIN=portal.example.com \
#     bash scripts/gen-panel-env.sh
#
# 可选环境变量：
#   ADMIN_DOMAIN   管理后台域名（默认 admin.cenkor.cn）
#   PORTAL_DOMAIN  用户中心域名（默认 portal.cenkor.cn）
#   PG_HOST/PG_PORT/PG_DB/PG_USER        默认 127.0.0.1 / 5432 / cenkor / cenkor
#   REDIS_HOST/REDIS_PORT/REDIS_DB       默认 127.0.0.1 / 6379 / 5
#   MINIO_HOST/MINIO_PORT/MINIO_USER     默认 127.0.0.1 / 9000 / minio
#   S3_ENDPOINT                          默认 http://$MINIO_HOST:$MINIO_PORT
#   PG_PASSWORD / REDIS_PASSWORD / MINIO_PASSWORD / SECRET_KEY
#                                        不传则随机生成
# =============================================================
set -euo pipefail

cd "$(dirname "$0")/.."

ENV_FILE="${ENV_FILE:-backend/.env}"
FORCE=0
if [ "${1:-}" = "--force" ]; then
  FORCE=1
fi

if [ -f "$ENV_FILE" ] && [ "$FORCE" -ne 1 ]; then
  echo "⚠️  $ENV_FILE 已存在，未做任何修改。" >&2
  echo "    确认覆盖请执行：bash scripts/gen-panel-env.sh --force" >&2
  exit 1
fi

if ! command -v openssl >/dev/null 2>&1; then
  echo "✗ 缺少 openssl，无法生成随机密码" >&2
  exit 1
fi

rand_pw() {
  # 只保留字母数字，避免密码里的 / + = 破坏 DATABASE_URL / REDIS_URL
  openssl rand -base64 64 | tr -dc 'A-Za-z0-9' | cut -c1-"${1:-24}"
}

ADMIN_DOMAIN="${ADMIN_DOMAIN:-admin.cenkor.cn}"
PORTAL_DOMAIN="${PORTAL_DOMAIN:-portal.cenkor.cn}"

PG_HOST="${PG_HOST:-127.0.0.1}"
PG_PORT="${PG_PORT:-5432}"
PG_DB="${PG_DB:-cenkor}"
PG_USER="${PG_USER:-cenkor}"

REDIS_HOST="${REDIS_HOST:-127.0.0.1}"
REDIS_PORT="${REDIS_PORT:-6379}"
REDIS_DB="${REDIS_DB:-5}"

MINIO_HOST="${MINIO_HOST:-127.0.0.1}"
MINIO_PORT="${MINIO_PORT:-9000}"
MINIO_USER="${MINIO_USER:-minio}"
S3_ENDPOINT="${S3_ENDPOINT:-http://${MINIO_HOST}:${MINIO_PORT}}"

PG_PW="${PG_PASSWORD:-$(rand_pw 28)}"
REDIS_PW="${REDIS_PASSWORD:-$(rand_pw 24)}"
MINIO_PW="${MINIO_PASSWORD:-$(rand_pw 28)}"
SECRET_KEY="${SECRET_KEY:-$(openssl rand -hex 32)}"

umask 077
cat > "$ENV_FILE" <<EOF
# =============================================================
# Cenkor Admin · 宝塔面板（宿主机 + 宝塔）生产环境
# 生成时间: $(date -Iseconds)
# ⚠️ 含明文密码，权限 600，禁止提交 git
# =============================================================

# ---- 应用 ----
APP_NAME=Cenkor Admin
APP_ENV=production
DEBUG=false

# ---- 安全（SECRET_KEY 必须 >= 32 字符）----
SECRET_KEY=$SECRET_KEY
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=7
COOKIE_SECURE=true
RATE_LIMIT_PER_MINUTE=300

# ---- PostgreSQL（面板安装，5432）----
POSTGRES_DB=$PG_DB
POSTGRES_USER=$PG_USER
POSTGRES_PASSWORD=$PG_PW
POSTGRES_HOST=$PG_HOST
POSTGRES_PORT=$PG_PORT
DATABASE_URL=postgresql+asyncpg://$PG_USER:$PG_PW@$PG_HOST:$PG_PORT/$PG_DB
DATABASE_URL_SYNC=postgresql+psycopg2://$PG_USER:$PG_PW@$PG_HOST:$PG_PORT/$PG_DB
DB_POOL_SIZE=10
DB_MAX_OVERFLOW=20
DB_ECHO=false

# ---- Redis（面板安装，6379）----
REDIS_URL=redis://:$REDIS_PW@$REDIS_HOST:$REDIS_PORT/$REDIS_DB

# ---- MinIO（宿主机原生，9000）----
# ⚠️ S3_ENDPOINT 也是浏览器访问图片的地址：只写 127.0.0.1 会导致图片打不开。
#   生产请改成 http://服务器公网IP:9000 或 https://minio.你的域名（见部署文档 §7.6）
S3_ENDPOINT=$S3_ENDPOINT
S3_API_PORT=$MINIO_PORT
S3_ACCESS_KEY=$MINIO_USER
S3_SECRET_KEY=$MINIO_PW
S3_BUCKET_PUBLIC=cenkor-public
S3_BUCKET_PRIVATE=cenkor-private
S3_REGION=us-east-1

# ---- 域名 / CORS ----
PUBLIC_BASE_URL=https://$ADMIN_DOMAIN
PORTAL_PUBLIC_URL=https://$PORTAL_DOMAIN
CORS_ORIGINS=https://$ADMIN_DOMAIN,https://$PORTAL_DOMAIN
MARKET_HUB_URL=https://portal.cenkor.cn
CENKOR_CLOUD_URL=

# ---- 飞书 OAuth（不用就留空）----
FEISHU_APP_ID=
FEISHU_APP_SECRET=
FEISHU_REDIRECT_URI=https://$ADMIN_DOMAIN/auth/feishu/callback

# ---- SMTP（不用就留空）----
SMTP_HOST=
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=noreply@cenkor.cn
SMTP_USE_TLS=true

# ---- AI（不用就保持 false；后台可视化配置优先）----
AI_ENABLED=false
AI_PROVIDER=openai
AI_BASE_URL=https://api.openai.com/v1
AI_API_KEY=
AI_CHAT_MODEL=gpt-4o-mini
AI_EMBED_MODEL=text-embedding-3-small
AI_EMBED_DIM=1536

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
EOF

chmod 600 "$ENV_FILE"
if id www >/dev/null 2>&1; then
  chown www:www "$ENV_FILE"
fi

echo "✓ 已生成 $ENV_FILE（权限 600）"
echo ""
echo "================ 生成的密码（请立即备份）================"
echo "  PostgreSQL 密码 : $PG_PW"
echo "  Redis 密码      : $REDIS_PW"
echo "  MinIO 密码      : $MINIO_PW"
echo "  SECRET_KEY      : $SECRET_KEY"
echo "=========================================================="
echo ""
echo "⚠️  检查 S3_ENDPOINT：当前为 $S3_ENDPOINT"
echo "    它是浏览器访问图片的地址；若前端在公网，请改成"
echo "    http://服务器公网IP:9000 或 https://minio.你的域名（文档 §5.6）。"
echo ""
echo "下一步（把下面三组命令分别在服务器执行）："
echo ""
echo "【1】创建 PostgreSQL 用户与数据库（用 postgres 超级用户执行）"
cat <<SQL
  /www/server/pgsql/bin/psql -U postgres -d postgres <<'EOSQL'
  CREATE USER $PG_USER WITH PASSWORD '$PG_PW';
  CREATE DATABASE $PG_DB OWNER $PG_USER ENCODING 'UTF8' TEMPLATE template0;
  \\c $PG_DB
  GRANT ALL ON SCHEMA public TO $PG_USER;
  EOSQL
SQL
echo ""
echo "【2】Redis 设密码：面板 → 软件商店 → Redis → 配置修改，加入一行"
echo "  requirepass $REDIS_PW"
echo "  保存后重载 Redis。"
echo ""
echo "【3】MinIO：写入 /etc/default/minio 后重启 minio 服务"
cat <<MINIO
  MINIO_ROOT_USER=$MINIO_USER
  MINIO_ROOT_PASSWORD=$MINIO_PW
MINIO
echo ""
echo "⚠️  .env 里的数据库/Redis/MinIO 密码必须与面板上实际设置的一致；"
echo "    面板里改了密码，就回来同步修改 $ENV_FILE。"
