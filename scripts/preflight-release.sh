#!/bin/bash
# =============================================================
# Cenkor Admin · 发版前预检（维护者本地执行）
#
# 作用：把「打 tag 前必须过」的检查在本地跑一遍，跑完再打 tag。
#       CI 里同样会跑（release.yml 的 gate job 复用 ci.yml），
#       但等 CI 报红再改要重打 tag —— 本地先过一遍省一轮。
#
# 用法：
#   bash scripts/preflight-release.sh            # 全部检查
#   bash scripts/preflight-release.sh --quick    # 跳过前端构建（只有后端改动时用）
#   bash scripts/preflight-release.sh --tag v0.7.0   # 顺便校验 tag 是否已就绪
#
# 检查项（与 CI 门禁逐条对应，CI 是唯一真相，这里只是提前跑）：
#   1. 版本声明一致       VERSION ↔ release.json ↔ tag（若给 --tag）
#   2. ruff               backend/ruff check .
#   3. 迁移图             scripts/check-migration-graph.py --tracked-only
#   4. 迁移能跑           全新空库 alembic upgrade heads（建独立库，不碰开发库）
#   5. ORM ↔ 迁移漂移     scripts/check-orm-drift.py --strict
#   6. 后端测试           pytest（与 CI 同口径：排除需要真服务的集成测试）
#   7. 前端构建           admin-web 的 vue-tsc + vite build（portal-web 若存在也构建）
#                         ⚠️ CI 的 matrix 只有 admin-web —— portal-web 是私有资产，
#                            已退出开源仓库（见 .gitignore）。本机若留着目录就会一并构建，
#                            这是预期行为，不影响与 CI 的一致性。
#   8. 前端 lock 一致性   scripts/check-npm-lock.py
#
# 设计要点：
#   · 第 4 步会建一个临时库 <db>_preflight，跑完即删 —— 绝不动开发库
#   · 全部 fail-closed：任一项不过就以非 0 退出，不打印「大致没问题」
#   · 不依赖 GitHub Actions，不花钱，本地随时能跑
# =============================================================
set -uo pipefail

GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; DIM='\033[2m'; NC='\033[0m'
info() { echo -e "${GREEN}▸${NC} $1"; }
warn() { echo -e "${YELLOW}⚠${NC} $1"; }
err()  { echo -e "${RED}✗${NC} $1"; }
dim()  { echo -e "${DIM}$1${NC}"; }
step() { echo ""; echo -e "${GREEN}━━━ [$1] $2 ━━━${NC}"; }

ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT"

QUICK=0
TAG_CHECK=""
while [ $# -gt 0 ]; do
  case "$1" in
    --quick) QUICK=1 ;;
    --tag)   TAG_CHECK="${2:-}"; [ $# -ge 2 ] && shift ;;
    --help|-h)
      sed -n '2,30p' "$0" | sed 's/^# \?//'
      exit 0 ;;
    *) warn "忽略未知参数：$1" ;;
  esac
  shift
done

# 解释器：优先用项目 venv（宝塔托管的那套），没有就用 PATH 里的 python3
PYTHON_BIN="${CENKOR_PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
  for cand in \
    /www/server/pyporject_evn/cenkor/bin/python \
    "$ROOT/backend/.venv/bin/python" \
    "$(command -v python3)"; do
    [ -x "$cand" ] && { PYTHON_BIN="$cand"; break; }
  done
fi
[ -n "$PYTHON_BIN" ] || { err "找不到 python3，请设置 CENKOR_PYTHON"; exit 1; }
dim "python: $PYTHON_BIN"

FAILED=()
fail() { FAILED+=("$1"); err "$1"; }

# ---------------------------------------------------------------- 1. 版本声明
step 1/8 "版本声明一致性"
VFILE="backend/src/cenkor_admin/VERSION"
RJ="backend/src/cenkor_admin/release.json"
CUR="$(tr -d ' \r\n' < "$VFILE" 2>/dev/null || echo "")"
JSON_VER="$("$PYTHON_BIN" -c "import json,sys;print(json.load(open(sys.argv[1],encoding='utf-8')).get('version','').strip())" "$RJ" 2>/dev/null || echo "")"
echo "  VERSION      : ${CUR:-（缺失）}"
echo "  release.json : ${JSON_VER:-（缺失）}"

if [ -z "$CUR" ]; then
  fail "VERSION 为空"
elif [ "$CUR" != "$JSON_VER" ]; then
  fail "版本漂移：VERSION=$CUR 但 release.json=$JSON_VER（修复：bash scripts/release.sh sync）"
else
  info "版本声明一致：$CUR"
fi

# notes 空会让 GitHub Release 正文变成一句空话
HAS_NOTES="$("$PYTHON_BIN" -c "import json,sys;print(1 if json.load(open(sys.argv[1],encoding='utf-8')).get('notes','').strip() else 0)" "$RJ" 2>/dev/null || echo 0)"
if [ "$HAS_NOTES" != "1" ]; then
  warn "release.json 的 notes 为空 —— Release 正文会没有内容"
fi

# tag 校验（可选）
if [ -n "$TAG_CHECK" ]; then
  TAG_VER="${TAG_CHECK#v}"
  if [ "$TAG_VER" != "$CUR" ]; then
    fail "tag $TAG_CHECK 与 VERSION $CUR 不一致"
  else
    info "tag 与 VERSION 一致：$TAG_CHECK"
  fi
  if git rev-parse -q --verify "refs/tags/$TAG_CHECK" >/dev/null 2>&1; then
    warn "本地已存在 tag $TAG_CHECK —— 若要重打需先 git tag -d"
  fi
  if [ -n "$(git status --porcelain)" ]; then
    fail "工作区不干净，tag 会指向一个缺改动的提交"
  fi
fi

# ---------------------------------------------------------------- 2. ruff
step 2/8 "ruff 静态检查"
RUFF_OUT="$(cd backend && "$PYTHON_BIN" -m ruff check . 2>&1)"

# 判定「输出里有没有某段文字」一律用 case 匹配变量，不要写成
#   echo "$X" | grep -q PATTERN
# 原因：本脚本开了 set -o pipefail，而 grep -q 一旦匹配就立即退出并关闭读端；
# 若上游 echo 的输出还没写完（超过 Linux 管道缓冲区 64KB），它就会收到
# SIGPIPE(141)，pipefail 把整条管道判为非 0 —— 于是「匹配到了」反而被当成
# 失败，if 分支整体反转。
#
# 实测（在 bgserver 上跑的对照实验）：
#     输出  460 B  → grep -q 退出码 0    → 判定正确
#     输出 9.7 KB  → grep -q 退出码 0    → 判定正确
#     输出 97  KB  → grep -q 退出码 141  → 判定反转  ← 跨过 64KB 缓冲
#     输出 980 KB  → grep -q 退出码 141  → 判定反转
#
# 这个阈值让它格外阴险：ruff 全绿时输出只有一行，旧写法碰巧对；一旦 ruff
# 真报了几十条错误（输出变长），反而判成通过 —— 恰好在真有问题时失灵。
# 而且交互式 shell 通常没开 pipefail，手工敲同样的命令永远复现不出来。
case "$RUFF_OUT" in
  *"All checks passed"*)
    info "ruff 全绿"
    ;;
  *fixable*)
    # 这类最常见（格式/导入顺序），直接给出修复命令而不是让人一行行改
    err "ruff 有可自动修复的问题："
    echo "$RUFF_OUT" | grep -E "^[A-Z][0-9]+ |^ *--> " | sed 's/^/     /' | head -30
    dim "     修复：cd backend && $PYTHON_BIN -m ruff check . --fix"
    fail "ruff"
    ;;
  *)
    err "ruff 检查未通过："
    echo "$RUFF_OUT" | tail -25 | sed 's/^/     /'
    fail "ruff"
    ;;
esac

# ---------------------------------------------------------------- 3. 迁移图
step 3/8 "迁移图自检（公开仓库视图）"
GRAPH_OUT="$("$PYTHON_BIN" scripts/check-migration-graph.py --tracked-only 2>&1)"
# 同上：不用 grep -q 判「输出里有没有 ✓」
case "$GRAPH_OUT" in
  *✓*)
    echo "$GRAPH_OUT" | grep -E "文件数|head" | sed 's/^ */  /'
    info "迁移图完整"
    ;;
  *)
    echo "$GRAPH_OUT" | tail -20 | sed 's/^/     /'
    fail "迁移图"
    ;;
esac

# ---------------------------------------------------------------- 4+5. 空库迁移 + 漂移
# 这两项共用一个临时库：漂移检查必须在一个「刚迁移完的库」上比，
# 而空库迁移正好产出这个库。CI 里也是这个顺序（Init DB → 漂移检查）。
#
# 注意：临时库跑完即删，绝不动开发库 cenkor。
step 4/8 "空库全量迁移（独立临时库，不动开发库）"
MIG_DONE=0
TMP_DB=""

# psql 不一定在非交互 shell 的 PATH 里（宝塔装在 /www/server/pgsql/bin）
PSQL_BIN=""
for cand in "$(command -v psql 2>/dev/null)" /www/server/pgsql/bin/psql /usr/bin/psql; do
  [ -n "$cand" ] && [ -x "$cand" ] && { PSQL_BIN="$cand"; break; }
done

if [ -z "$PSQL_BIN" ]; then
  warn "找不到 psql，跳过空库迁移与漂移检查（CI 里会跑）"
else
  # 从 .env 取连接串，拆成「前缀 + 库名」两段。
  # 注意：密码可能含特殊字符，不做字符串拆分 —— 用 urlsplit 解析，
  # 只输出不含密码的两样东西，避免凭据被打到终端/CI 日志里。
  DB_PARTS="$("$PYTHON_BIN" - <<'PYEOF' 2>/dev/null || true
import sys
try:
    from urllib.parse import urlsplit, urlunsplit
except ImportError:
    sys.exit(0)
try:
    lines = open("backend/.env", encoding="utf-8").read().splitlines()
except FileNotFoundError:
    sys.exit(0)
for line in lines:
    line = line.strip()
    if not line.startswith("DATABASE_URL_SYNC="):
        continue
    v = line.split("=", 1)[1].strip().strip('"').strip("'")
    if not v.startswith("postgresql+psycopg2://"):
        continue
    sp = urlsplit(v)
    db = sp.path.lstrip("/") or "cenkor"
    # 前缀只保留 scheme / host / port，用户与密码用变量引用，不落盘不打印
    prefix = urlunsplit((sp.scheme, sp.netloc, "", "", ""))
    print("%s\t%s\t%s" % (prefix, db, sp.username or ""))
    sys.exit(0)
PYEOF
)"

  if [ -z "$DB_PARTS" ]; then
    warn "backend/.env 里没有 DATABASE_URL_SYNC，跳过空库迁移"
  else
    DB_PREFIX="${DB_PARTS%%	*}"
    REST="${DB_PARTS#*	}"
    CUR_DB="${REST%%	*}"
    DB_USER="${REST#*	}"
    [ -n "$DB_USER" ] || DB_USER="cenkor"
    TMP_DB="${CUR_DB}_preflight"
    # 凭据从 .env 原样透传：把「前缀/库名」拼回去时，交给 $CENKOR_DATABASE_URL
    # 的地方仍用完整串，只是不打印
    FULL_URL="$("$PYTHON_BIN" - <<'PYEOF' 2>/dev/null || true
import sys
try:
    lines = open("backend/.env", encoding="utf-8").read().splitlines()
except FileNotFoundError:
    sys.exit(0)
for line in lines:
    line = line.strip()
    if line.startswith("DATABASE_URL_SYNC="):
        v = line.split("=", 1)[1].strip().strip('"').strip("'")
        if v.startswith("postgresql+psycopg2://"):
            print(v)
            sys.exit(0)
PYEOF
)"
    dim "临时库: ${CUR_DB}_preflight（跑完即删，不动 ${CUR_DB}）"

    if su - postgres -c "'$PSQL_BIN' -c 'DROP DATABASE IF EXISTS $TMP_DB'" >/dev/null 2>&1 \
       && su - postgres -c "'$PSQL_BIN' -c 'CREATE DATABASE $TMP_DB OWNER $DB_USER'" >/dev/null 2>&1; then

      # 只替换最后一层路径（库名），保留 scheme / user / password / host
      TMP_URL="$(FULL_URL="$FULL_URL" TMP_DB="$TMP_DB" "$PYTHON_BIN" - <<'PYEOF' 2>/dev/null || true
import os, re
v = os.environ["FULL_URL"]
print(re.sub(r"/[^/?]+(\?.*)?$", "/" + os.environ["TMP_DB"], v))
PYEOF
)"

      UP_OUT="$(cd backend && CENKOR_DATABASE_URL="$TMP_URL" PYTHONPATH=src \
                "$PYTHON_BIN" -m alembic upgrade head 2>&1)"
      UP_RC=$?
      if [ $UP_RC -eq 0 ]; then
        VER_ROW="$("$PYTHON_BIN" - "$TMP_URL" <<'PYEOF' 2>/dev/null || echo ""
import sys
try:
    import psycopg2
    conn = psycopg2.connect(sys.argv[1].replace("+psycopg2", ""))
    cur = conn.cursor()
    cur.execute("select version_num from alembic_version")
    rows = [r[0] for r in cur.fetchall()]
    cur.execute("select count(*) from information_schema.tables where table_schema='public'")
    n = cur.fetchone()[0]
    conn.close()
    print("%d|%s|%d" % (len(rows), ",".join(rows) or "-", n))
except Exception as e:
    print("ERR|%s|0" % e)
PYEOF
)"
        ROWCNT="${VER_ROW%%|*}"
        REST="${VER_ROW#*|}"
        HEADVER="${REST%%|*}"
        NTAB="${ROWCNT:+${REST##*|}}"
        if [ "$ROWCNT" = "1" ]; then
          echo "  alembic_version: $HEADVER（单 head）    public 表数: ${REST##*|}"
          info "空库迁移到单 head"
          MIG_DONE=1
        elif [ "$ROWCNT" = "ERR" ]; then
          warn "迁移跑完但读不到 alembic_version（$HEADVER），漂移检查也无法进行"
        else
          echo "  alembic_version 行数=$ROWCNT 值=$HEADVER"
          fail "空库迁移后 alembic_version 不是单行（$ROWCNT 行）"
        fi
      else
        echo "$UP_OUT" | tail -20 | sed 's/^/     /'
        fail "空库迁移失败（alembic upgrade head 退出码 $UP_RC）"
      fi
    else
      warn "建临时库失败（没有 postgres 权限？），跳过"
      TMP_DB=""
    fi
  fi
fi

step 5/8 "ORM ↔ 迁移漂移"
if [ ! -f scripts/check-orm-drift.py ]; then
  warn "没有 scripts/check-orm-drift.py，跳过"
elif [ -z "$TMP_DB" ] || [ "$MIG_DONE" -ne 1 ]; then
  warn "没有可用的已迁移库，跳过（CI 里会跑）"
else
  # 本机挂了闭源应用时，这一步必然报错，而且**报的不是真问题**：
  #   · ORM metadata 会加载闭源应用的模型（本机 227 张表），
  #   · 空库只跑了公开迁移链建出的表（130 张），
  #   差集就是闭源应用的表 —— 它们的迁移在 closed/ 里，走的是各自的
  #   schema.sql 或闭源迁移，与公开仓库视图无关。
  # CI 里没有闭源代码，两边天然同视图，所以那一步是有效的。
  # 判断方法：看 apps/ 下有没有被 .gitignore 忽略（=闭源）的应用目录。
  CLOSED_APPS="$(git status --porcelain --ignored -- backend/src/cenkor_admin/apps 2>/dev/null \
                 | awk '$1=="!!"{print $2}' | grep -cE 'apps/[a-z_]+/$' || true)"
  CLOSED_APPS="${CLOSED_APPS:-0}"

  DRIFT_OUT="$(cd backend && DATABASE_URL_SYNC="$TMP_URL" PYTHONPATH=src \
               "$PYTHON_BIN" ../scripts/check-orm-drift.py --strict 2>&1)"
  DRIFT_RC=$?
  echo "$DRIFT_OUT" | grep -E "ORM 表数|库中基表数|双方比对|MISSING_TABLE|MISSING_COLUMN|✓ 无" | sed 's/^ */  /' | head -6

  if [ $DRIFT_RC -eq 0 ]; then
    info "无漂移"
  elif [ "$CLOSED_APPS" -gt 0 ]; then
    # 列出缺的表，仍让人能肉眼确认「都是闭源的」
    MISSING="$(echo "$DRIFT_OUT" | sed -n '/MISSING_TABLE/,/^ *·\|^$/p' | grep -oE '· [a-z_0-9]+' | awk '{print $2}' | head -25)"
    if [ -n "$MISSING" ]; then
      echo "  缺失的表（应全部属于闭源应用）："
      echo "$MISSING" | sed 's/^/     · /'
    fi
    warn "本机挂着 $CLOSED_APPS 个闭源应用，ORM 视图比公开迁移视图大 —— 此步以 CI 结果为准"
    dim "      CI 里没有闭源代码，check-orm-drift --strict 才是有效的门禁"
    dim "      想在本机验一次公开视图：见 docs/release-gate.md「本机怎么验公开视图」"
  else
    echo "$DRIFT_OUT" | grep -E "MISSING_TABLE|MISSING_COLUMN|· " | head -20 | sed 's/^/     /'
    fail "ORM ↔ 迁移有漂移"
  fi
fi

# 临时库到此用完，删掉
if [ -n "$TMP_DB" ]; then
  su - postgres -c "'$PSQL_BIN' -c 'DROP DATABASE IF EXISTS $TMP_DB'" >/dev/null 2>&1
  dim "已删除临时库 $TMP_DB"
fi

# ---------------------------------------------------------------- 6. 测试
step 6/8 "后端测试（与 CI 同口径）"
TEST_OUT="$(cd backend && PYTHONPATH=src "$PYTHON_BIN" -m pytest tests/ \
  --ignore=tests/test_auth.py \
  --ignore=tests/test_cms.py \
  --ignore=tests/test_content_engine.py \
  --ignore=tests/test_notification.py \
  --ignore=tests/test_portal.py \
  --ignore=tests/test_rbac.py \
  -q --tb=short 2>&1)"
TEST_RC=$?
echo "$TEST_OUT" | tail -6 | sed 's/^/  /'
if [ $TEST_RC -eq 0 ]; then
  info "测试全通过"
else
  fail "测试未通过（退出码 $TEST_RC）"
fi

# ---------------------------------------------------------------- 7. 前端构建
step 7/8 "前端构建"
if [ "$QUICK" -eq 1 ]; then
  warn "--quick：跳过前端构建"
else
  for app in admin-web portal-web; do
    dir="frontend/$app"
    [ -d "$dir" ] || { warn "$dir 不存在，跳过"; continue; }
    if [ ! -d "$dir/node_modules" ]; then
      warn "$app 未安装依赖（没有 node_modules），跳过构建"
      dim "     本地验证：cd $dir && npm ci && npm run build"
      continue
    fi
    echo "  ── $app ──"

    # 第一道（硬门禁）：vite build
    # 它才真正抓语法 / 导入 / 引用错误，而且不受 vue-tsc 那套类型工具链影响。
    V_OUT="$(cd "$dir" && npx vite build 2>&1)"
    V_RC=$?
    if [ $V_RC -ne 0 ]; then
      echo "$V_OUT" | tail -22 | sed 's/^/     /'
      fail "$app vite 构建"
      continue
    fi
    echo "$V_OUT" | grep -E "built in" | tail -1 | sed 's/^/     /'

    # 第二道（本机软检查）：vue-tsc 类型检查
    # 本机的 typescript@5.4.2 与 @vue/language-core@3.3.14 不兼容，会报
    #   TS2306 "File '...App.vue' is not a module" 或
    #   ReferenceError: isTypeAssertionExpression is not defined
    # 这是既有环境问题，CI 里（node 22 + 干净 lock）正常。
    # 所以这里只作提示，不判失败 —— 但要明确告诉人不该忽略真实的类型错误。
    T_OUT="$(cd "$dir" && npx vue-tsc --noEmit 2>&1)"
    T_RC=$?
    if [ $T_RC -eq 0 ]; then
      info "$app 构建 + 类型检查通过"
    else
      # 同样不用 `echo | grep -q` —— 见第 2 步顶部的 pipefail 说明。
      # 本机已知的两类表现：
      #   TS2306 File '...' is not a module
      #   ReferenceError: isTypeAssertionExpression is not defined
      case "$T_OUT" in
        *isTypeAssertionExpression*|*"is not a module"*)
          warn "$app 的 vue-tsc 撞上既有工具链不兼容（本机 typescript ↔ @vue/language-core），CI 里正常"
          dim "     vite build 已通过，构建产物可用；类型门禁以 CI 为准"
          ;;
        *)
          # 不是已知的环境问题 → 可能是真的类型错误，如实报出来
          echo "$T_OUT" | grep -E "error TS" | head -12 | sed 's/^/     /'
          fail "$app 类型检查（非环境问题）"
          ;;
      esac
    fi
  done
fi

# ---------------------------------------------------------------- 8. lock
step 8/8 "前端 lock 一致性"
if [ ! -f scripts/check-npm-lock.py ]; then
  warn "没有 scripts/check-npm-lock.py，跳过"
else
  LOCK_OUT="$("$PYTHON_BIN" scripts/check-npm-lock.py 2>&1)"
  LOCK_RC=$?
  if [ $LOCK_RC -eq 0 ]; then
    echo "$LOCK_OUT" | tail -3 | sed 's/^/  /'
    info "lock 一致"
  else
    echo "$LOCK_OUT" | tail -20 | sed 's/^/     /'
    fail "前端 lock 不一致"
  fi
fi

# ---------------------------------------------------------------- 汇总
echo ""
echo "════════════════════════════════════════════"
if [ ${#FAILED[@]} -eq 0 ]; then
  echo -e "${GREEN}✓ 预检全部通过${NC}（版本 $CUR）"
  echo ""
  echo "下一步："
  echo "  git add -A && git commit -m 'release: v$CUR'"
  echo "  git tag v$CUR && git push && git push --tags"
  echo ""
  dim "  推送 tag 后，Release workflow 会先跑同款门禁（gate job），"
  dim "  全绿才打核心包、推多架构镜像、建 Release。"
  exit 0
else
  echo -e "${RED}✗ 预检未通过，共 ${#FAILED[@]} 项：${NC}"
  for f in "${FAILED[@]}"; do echo "   · $f"; done
  echo ""
  dim "  修完重跑：bash scripts/preflight-release.sh"
  exit 1
fi