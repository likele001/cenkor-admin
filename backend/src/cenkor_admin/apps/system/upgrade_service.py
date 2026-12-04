"""核心平台在线升级服务（git 模式）。

设计：
  1. 检查更新：git fetch origin → 对比 HEAD..origin/main → 返回待更新提交列表
  2. 执行升级：git pull --ff-only origin main
       → pip install（requirements.txt 有变更时）
       → alembic upgrade heads
       → 前端重建 dist（frontend/ 或 docs/ 有变更时）
       → 提示用户手动重启
  3. 不自动重启后端（部署方式各异：宝塔/systemd/docker/supervisor，重启命令不同）
  4. 回滚：git reset --hard <旧commit> → 提示用户手动重启
  5. 升级前自动备份数据库（pg_dump），代码回滚靠 git

关于第 2 步为什么后来补了依赖与前端：

  原先只有 git pull + alembic。两个缺口：
    · 新版本一旦新增库，重启后直接 ImportError —— 服务起不来，比升级失败更糟；
    · dist 是未跟踪的构建产物，git pull 根本不更新它。升级后页面还是旧的
      （v0.7.1 改了 UpgradeView.vue，走面板升级看不到新提示，就是这个原因）。
  两者都按「有无变更」决定是否执行，避免每次升级白白多花一分钟。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import signal
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.system.models import UpgradeRun

log = structlog.get_logger()

ROOT = Path("/www/wwwroot/cenkor-admin").resolve()
BACKUP_DIR = Path("/www/backup/cenkor-admin")
PYTHON_BIN = "/www/server/pyporject_evn/cenkor/bin/python3"
PGDUMP_BIN = "/www/server/pgsql/bin/pg_dump"
BACKEND_PORT = 8002

_RUNNING_LOCK = asyncio.Lock()
_LOG_HOOKS: dict[int, list] = {}


def _now_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%d_%H%M%S")


def _truncate_log(text: str, max_bytes: int = 200 * 1024) -> str:
    if not text:
        return ""
    if len(text.encode("utf-8")) <= max_bytes:
        return text
    return text[-max_bytes:]


async def _append_log(run, db, line: str):
    run.log = _truncate_log((run.log or "") + line + "\n")
    try:
        await db.commit()
    except Exception:
        await db.rollback()
    hooks = _LOG_HOOKS.get(run.id, [])
    for h in hooks:
        with contextlib.suppress(Exception):
            await h(line)


def register_log_hook(run_id, hook):
    _LOG_HOOKS.setdefault(run_id, []).append(hook)


def unregister_log_hook(run_id, hook):
    if run_id in _LOG_HOOKS:
        _LOG_HOOKS[run_id] = [h for h in _LOG_HOOKS[run_id] if h != hook]


# ── Git 辅助 ────────────────────────────────────────────────────────────────

def repo_ready() -> tuple[bool, str]:
    """当前部署是否支持 git 在线升级。

    只有「代码目录就是 git 工作副本，且环境里有 git」才可用。
    Docker 部署把代码打进镜像（容器里没有 .git），因此必然不可用，
    这里直接给出原因，避免 /status、/resources 抛 500。
    """
    if not (ROOT / ".git").exists():
        return False, (
            f"当前部署不是 git 工作副本（{ROOT} 下没有 .git），"
            "无法在线升级；Docker 部署请在宿主机 git pull 后重新构建镜像"
        )
    if shutil.which("git") is None:
        return False, "当前环境未安装 git，无法在线升级"
    return True, ""


def _in_container() -> bool:
    return Path("/.dockerenv").exists()


def _host_repo_path() -> str | None:
    """推断宿主机上的仓库目录（容器内看不到真实路径时的兜底）。

    优先用 CENKOR_HOST_REPO；否则读 /proc/self/mountinfo：
    compose 把 ``./docs`` 挂到 ``/app/docs``，挂载源去掉末级就是仓库根目录。
    """
    env = os.environ.get("CENKOR_HOST_REPO", "").strip()
    if env:
        return env
    try:
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            parts = line.split()
            # 格式：id parent major:minor <挂载源> <挂载点> opts ... - fstype <设备>
            # bind 挂载时第 4 段（挂载源）就是宿主机上的绝对路径
            if len(parts) < 5 or parts[4] != "/app/docs":
                continue
            root = parts[3]
            if root.startswith("/") and root != "/":
                return str(Path(root).parent)
    except Exception:
        pass
    return None


def deploy_info() -> dict:
    """部署方式 + 是否支持在线升级 + 不支持时给出的升级命令。"""
    ok, reason = repo_ready()
    if ok:
        return {"mode": "git", "supported": True, "reason": "", "commands": []}

    if _in_container():
        repo = _host_repo_path()
        compose = os.environ.get("CENKOR_COMPOSE_FILE", "").strip() or "docker-compose.yml"
        return {
            "mode": "docker",
            "supported": False,
            "reason": "Docker 部署的代码在镜像里，容器内无法自行升级；请在宿主机执行下面的命令重新构建",
            "commands": [
                f"cd {repo}" if repo else "cd /path/to/cenkor-admin",
                "git pull",
                f"docker compose -f {compose} up -d --build",
            ],
        }

    return {
        "mode": "unknown",
        "supported": False,
        "reason": reason,
        "commands": [],
    }


async def _git(*args: str) -> tuple[int, str, str]:
    """执行 git 命令，返回 (returncode, stdout, stderr)。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", *args, cwd=str(ROOT),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError:
        return 127, "", "git 命令不可用（未安装或代码目录不存在）"
    out, err = await proc.communicate()
    return proc.returncode, out.decode("utf-8", errors="replace").strip(), err.decode("utf-8", errors="replace").strip()


async def _git_current_sha() -> str | None:
    code, out, _ = await _git("rev-parse", "HEAD")
    return out if code == 0 and out else None


async def _git_current_version() -> str:
    vf = ROOT / "backend/src/cenkor_admin/VERSION"
    if vf.exists():
        return vf.read_text().strip()
    sha = await _git_current_sha()
    return sha[:8] if sha else "unknown"


async def _git_fetch_origin() -> tuple[bool, str]:
    code, out, err = await _git("fetch", "origin", "main")
    if code != 0:
        return False, f"git fetch 失败：{err or out}"
    return True, out or "fetch ok"


async def _git_new_commits() -> list[dict]:
    """返回 origin/main 领先 HEAD 的提交列表。"""
    code, out, _ = await _git(
        "log", "HEAD..origin/main",
        "--format=%h|%ad|%s", "--date=short",
    )
    if code != 0 or not out:
        return []
    commits = []
    for line in out.split("\n"):
        line = line.strip()
        if not line or "|" not in line:
            continue
        parts = line.split("|", 2)
        if len(parts) == 3:
            commits.append({"sha": parts[0], "date": parts[1], "message": parts[2]})
    return commits


async def _git_pull_fast_forward() -> tuple[bool, str]:
    code, out, err = await _git("pull", "--ff-only", "origin", "main")
    msg = (out + "\n" + err).strip()
    return code == 0, msg


async def _git_reset_hard(sha: str) -> tuple[bool, str]:
    code, out, err = await _git("reset", "--hard", sha)
    msg = (out + "\n" + err).strip()
    return code == 0, msg


async def _git_status_clean() -> tuple[bool, str]:
    code, out, _ = await _git("status", "--porcelain")
    if code != 0:
        return False, "无法检查 git 状态"
    if out:
        return False, "工作区有未提交改动：\n" + out
    return True, ""


# ── 数据库备份 ──────────────────────────────────────────────────────────────

def _read_env_value(key: str) -> str:
    for fname in (".env.prod", ".env"):
        p = ROOT / fname
        if not p.exists():
            continue
        try:
            for line in p.read_text().splitlines():
                line = line.strip()
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip().strip("'\"")
        except Exception:
            pass
    return ""


async def _do_db_backup(run, db) -> str | None:
    """pg_dump 备份数据库，返回备份文件路径。"""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = _now_stamp()
    out_path = BACKUP_DIR / f"pg_{stamp}.sql.gz"

    db_user = _read_env_value("POSTGRES_USER") or "cenkor"
    db_name = _read_env_value("POSTGRES_DB") or "cenkor"
    db_pass = _read_env_value("POSTGRES_PASSWORD")
    db_port = _read_env_value("POSTGRES_PORT") or "5432"

    await _append_log(run, db, f"▸ 备份数据库 {db_name} → {out_path}")

    # 尝试 docker exec
    try:
        ps = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            capture_output=True, text=True, timeout=10,
        )
        if ps.returncode == 0 and "cenkor-postgres" in ps.stdout:
            dump = subprocess.run(
                ["docker", "exec", "-i", "cenkor-postgres", "pg_dump", "-U", db_user, db_name],
                capture_output=True, timeout=300,
            )
            if dump.returncode == 0:
                import gzip
                out_path.write_bytes(gzip.compress(dump.stdout))
                await _append_log(run, db, "  ✓ 数据库备份完成（docker）")
                return str(out_path)
    except Exception:
        pass

    # 直连 pg_dump
    try:
        env = os.environ.copy()
        env["PGPASSWORD"] = db_pass
        dump = subprocess.run(
            [PGDUMP_BIN, "-h", "127.0.0.1", "-p", db_port, "-U", db_user, db_name],
            capture_output=True, timeout=300, env=env,
        )
        if dump.returncode == 0:
            import gzip
            out_path.write_bytes(gzip.compress(dump.stdout))
            await _append_log(run, db, "  ✓ 数据库备份完成（直连）")
            return str(out_path)
        else:
            await _append_log(run, db, f"  ⚠ pg_dump 失败：{dump.stderr.decode()[:200]}")
    except FileNotFoundError:
        await _append_log(run, db, "  ⚠ pg_dump 未安装，跳过数据库备份")
    except Exception as e:
        await _append_log(run, db, f"  ⚠ 数据库备份异常：{e}")

    return None


# ── Alembic 迁移 ────────────────────────────────────────────────────────────

async def _alembic_upgrade(run, db) -> tuple[bool, str]:
    """跑 alembic upgrade heads（单 head 时与 head 等价；挂载点漏顺延时不至于全链失败）。"""
    await _append_log(run, db, "▸ alembic upgrade heads（数据库迁移）")
    proc = await asyncio.create_subprocess_exec(
        PYTHON_BIN, "-m", "alembic", "upgrade", "heads",
        cwd=str(ROOT / "backend"),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "PYTHONPATH": "src"},
    )
    out, _ = await proc.communicate()
    text = out.decode("utf-8", errors="replace")
    for line in text.strip().split("\n")[-20:]:
        if line.strip():
            await _append_log(run, db, "  " + line.strip())
    if proc.returncode == 0:
        await _append_log(run, db, "  ✓ 数据库迁移完成")
        return True, text
    else:
        await _append_log(run, db, f"  ✗ 数据库迁移失败（exit={proc.returncode}）")
        return False, text


# ── 依赖安装 ────────────────────────────────────────────────────────────────

async def _pip_install(run, db) -> tuple[bool, str]:
    """安装后端依赖。只在 requirements.txt 有变更时调用。

    失败必须让升级中止：依赖装不上却继续走完，等于把服务留在「重启就崩」
    的状态，比升级失败更难收拾。抛错后由 run_upgrade 的 except 回滚代码。

    装之前留一份 pip freeze 快照 —— pip 把新版本装上但业务跑不通时，
    照着它就能退回原样，不用靠记忆拼版本号。
    """
    req = ROOT / "backend/requirements.txt"
    await _append_log(run, db, "▸ pip install -r backend/requirements.txt（依赖有变更，预计 10~60 秒）")

    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    snap = BACKUP_DIR / f"req-before-{_now_stamp()}.txt"
    try:
        proc = await asyncio.create_subprocess_exec(
            PYTHON_BIN, "-m", "pip", "freeze",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=60)
        if proc.returncode == 0:
            snap.write_bytes(out)
            await _append_log(run, db, f"  依赖快照 → {snap}")
    except Exception:
        pass

    try:
        proc = await asyncio.create_subprocess_exec(
            PYTHON_BIN, "-m", "pip", "install",
            "--disable-pip-version-check", "-q", "-r", str(req),
            cwd=str(ROOT / "backend"),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
    except TimeoutError:
        # 这里只能 kill 自己：pip 子进程没开独立会话，用 killpg 会连后端一起杀掉
        with contextlib.suppress(Exception):
            proc.kill()
        await _append_log(run, db, "  ✗ pip install 超时（600 秒），已终止")
        return False, "timeout"

    text = out.decode("utf-8", errors="replace")
    for line in text.strip().split("\n")[-25:]:
        if line.strip():
            await _append_log(run, db, "  " + line.strip())

    if proc.returncode != 0:
        await _append_log(run, db, f"  ✗ 依赖安装失败（exit={proc.returncode}）")
        if snap.exists():
            await _append_log(run, db, f"  恢复依赖：{PYTHON_BIN} -m pip install -r {snap}")
        return False, text

    await _append_log(run, db, "  ✓ 依赖安装完成")

    # pip 遇到声明互斥时不报错，只挑一个能装上的组合装完。2026-11-03 的教训：
    # 生产 aiobotocore 长期停在 2.5.0（钉死 botocore 1.29.x），与 boto3>=1.34
    # 冲突已久，全程零告警，直到手工 pip check 才暴露。这里顺手对账，
    # 冲突只警告不阻断 —— 与 scripts/upgrade.sh 的口径保持一致。
    try:
        chk = await asyncio.create_subprocess_exec(
            PYTHON_BIN, "-m", "pip", "check",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        chk_out, _ = await asyncio.wait_for(chk.communicate(), timeout=120)
        chk_text = chk_out.decode("utf-8", errors="replace").strip()
        if "No broken requirements found" in chk_text:
            await _append_log(run, db, "  ✓ 依赖自洽（pip check）")
        else:
            await _append_log(run, db, "  ⚠ 依赖存在冲突（不阻断升级，但这是版本漂移信号）：")
            for line in chk_text.split("\n")[:8]:
                if line.strip():
                    await _append_log(run, db, "    " + line.strip())
    except Exception as exc:
        await _append_log(run, db, f"  ⚠ pip check 跳过：{exc}")

    return True, text


# ── 前端构建 ────────────────────────────────────────────────────────────────

# build-frontends.sh 会重建/覆盖的产物目录。构建前备份、失败还原，
# 避免「构建中途失败 → dist 半成品 → 后台白屏」这种更难收拾的局面。
_FE_ARTIFACTS = (
    "frontend/admin-web/dist",
    "frontend/landing-web/dist",
    "frontend/landing",
)
# 闭源前端（存在才构建），备份逻辑一样，但不参与变更判定
_FE_ARTIFACTS_OPTIONAL = (
    "frontend/portal-web/dist",
    "frontend/developer-web/dist",
)


def _npm_bin() -> str | None:
    """找 npm。后端由宝塔拉起，PATH 里含 /usr/bin；仍按常见位置兜底。"""
    found = shutil.which("npm")
    if found:
        return found
    for cand in (
        "/usr/bin/npm",
        "/usr/local/bin/npm",
        "/www/server/nodejs/current/bin/npm",
    ):
        if Path(cand).exists():
            return cand
    return None


async def _build_frontends(run, db, from_sha: str | None, to_sha: str | None) -> None:
    """前端源码有变更时重建 dist。

    为什么不能省：dist 是未跟踪的构建产物，git pull 不会更新它。
    升级后页面还是旧的，用户会以为升级没生效。

    失败只降级为警告：后端代码与迁移已经生效，不该因为前端构建失败
    把整个升级判死（那会让「后端好的、前端没跟上」变成「整次回滚」）。
    但会还原备份，避免留下半成品 dist 导致白屏。
    """
    if not from_sha or not to_sha:
        await _append_log(run, db, "  ⚠ 缺少对比基准，跳过前端构建（如页面未更新请手动构建）")
        return

    code, out, _ = await _git("diff", "--name-only", from_sha, to_sha)
    if code != 0:
        await _append_log(run, db, "  ⚠ 无法比对前端变更，跳过构建")
        return

    changed = [
        f for f in out.split("\n")
        # docs/ 也要算进来：landing-web 的 build 先跑 docs:sync
        # （copy-docs.mjs + gen-llms-txt.mjs），把 docs/ 生成到 public/docs-content。
        # 漏了它，改了文档也不会出现在线上文档中心。
        if f.startswith("frontend/") or f.startswith("docs/")
    ]
    if not changed:
        await _append_log(run, db, "  - frontend/ 与 docs/ 均无变更，跳过前端构建")
        return

    npm = _npm_bin()
    if not npm:
        await _append_log(run, db, "  ⚠ 未找到 npm，跳过前端构建")
        await _append_log(run, db, "    请手动执行：bash scripts/build-frontends.sh")
        return

    backup_dir = Path(f"/tmp/cenkor-fe-bak-{_now_stamp()}")
    backed: list[tuple[Path, Path]] = []
    for rel in _FE_ARTIFACTS + _FE_ARTIFACTS_OPTIONAL:
        src = ROOT / rel
        if not src.is_dir():
            continue
        dst = backup_dir / rel.replace("/", "__")
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            cp = await asyncio.create_subprocess_exec("cp", "-a", str(src), str(dst))
            await cp.communicate()
            if cp.returncode == 0:
                backed.append((src, dst))
        except Exception:
            pass

    await _append_log(
        run, db,
        f"▸ 前端产物需重建（frontend/ 与 docs/ 共 {len(changed)} 处变更，"
        "预计 30~90 秒；若依赖未装过会更久，请勿关闭页面）",
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            "bash", "scripts/build-frontends.sh",
            cwd=str(ROOT),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            env={**os.environ, "PATH": f"{Path(npm).parent}:{os.environ.get('PATH', '')}"},
            # 独立会话，超时时才能用 killpg 连 npm 派生的子进程一起收掉
            start_new_session=True,
        )
        out_bytes, _ = await asyncio.wait_for(proc.communicate(), timeout=900)
        rc = proc.returncode
        text = out_bytes.decode("utf-8", errors="replace")
    except TimeoutError:
        # 必须杀进程组：只 kill 父进程（bash）时，npm 与其子进程会留下继续吃 CPU，
        # 用户重试就会两个构建同时改同一个 dist。
        with contextlib.suppress(Exception):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        rc, text = -1, "前端构建超时（900 秒），已终止"
    except Exception as exc:
        rc, text = -1, f"前端构建无法启动：{exc}"

    for line in text.strip().split("\n")[-40:]:
        if line.strip():
            await _append_log(run, db, "  " + line.strip())

    if rc == 0:
        await _append_log(run, db, "  ✓ 前端构建完成")
        shutil.rmtree(backup_dir, ignore_errors=True)
        return

    await _append_log(run, db, f"  ✗ 前端构建失败（exit={rc}），还原旧产物")
    for src, dst in backed:
        with contextlib.suppress(Exception):
            shutil.rmtree(src, ignore_errors=True)
            shutil.copytree(dst, src, symlinks=True)
    shutil.rmtree(backup_dir, ignore_errors=True)
    await _append_log(run, db, "    后端已升级完成，仅前端未更新；请手动执行 bash scripts/build-frontends.sh")


# ── 对外接口 ────────────────────────────────────────────────────────────────

async def current_status(db: AsyncSession) -> dict:
    """当前版本 / 是否有 running 升级。"""
    info = deploy_info()
    supported = bool(info["supported"])
    if supported:
        cur_version = await _git_current_version()
        cur_sha = await _git_current_sha()
    else:
        cur_version = None
        cur_sha = None

    # 找 running 的 run
    stmt = select(UpgradeRun).where(UpgradeRun.status == "running").order_by(UpgradeRun.id.desc()).limit(1)
    result = await db.execute(stmt)
    running = result.scalar_one_or_none()

    return {
        "supported": supported,
        "deploy_mode": info["mode"],
        "reason": info["reason"],
        "commands": info["commands"],
        "current_version": cur_version,
        "current_sha": cur_sha,
        "backend_port": BACKEND_PORT,
        "running_run_id": running.id if running else None,
        "running_status": running.status if running else None,
    }


async def list_resources(force_refresh: bool = False) -> dict:
    """检查远程有没有新版本。返回提交列表。"""
    info = deploy_info()
    if not info["supported"]:
        return {
            "supported": False,
            "deploy_mode": info["mode"],
            "has_update": False,
            "current_version": None,
            "commits": [],
            "commits_count": 0,
            "commands": info["commands"],
            "error": info["reason"],
            "note": info["reason"],
        }

    fetched_ok, msg = await _git_fetch_origin()
    if not fetched_ok:
        return {
            "supported": True,
            "deploy_mode": "git",
            "has_update": False,
            "current_version": await _git_current_version(),
            "commits": [],
            "error": msg,
            "note": "git fetch 失败，无法检查更新",
        }

    commits = await _git_new_commits()
    cur_sha = await _git_current_sha()

    return {
        "supported": True,
        "deploy_mode": "git",
        "has_update": len(commits) > 0,
        "current_version": await _git_current_version(),
        "current_sha": cur_sha,
        "commits": commits,
        "commits_count": len(commits),
        "note": f"远程有 {len(commits)} 个新提交" if commits else "已是最新",
    }


async def download_resource(version: str, db) -> dict:
    """git 模式不需要单独下载包，直接返回提示。"""
    return {
        "ok": True,
        "note": "git 模式无需预下载，升级时直接 git pull",
    }


def _run_brief(r: UpgradeRun) -> dict:
    return {
        "id": r.id,
        "mode": r.mode,
        "source": r.source,
        "channel": r.channel,
        "from_version": r.from_version,
        "to_version": r.to_version,
        "status": r.status,
        "backup_path": r.backup_path,
        "pkg_path": r.pkg_path,
        "error": r.error,
        "notes": r.notes,
        "started_at": r.started_at.isoformat() if r.started_at else None,
        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
        "duration_ms": r.duration_ms,
        "operator_id": r.operator_id,
        "rollback_from_id": r.rollback_from_id,
    }


async def _publish_announcement(db, run, notes, user):
    """升级成功后尝试发公告（软依赖，失败不影响升级）。"""
    try:
        from cenkor_admin.apps.announcements.models import Announcement
        title = f"系统升级 {run.from_version} → {run.to_version}"
        body = notes or "系统已更新"
        ann = Announcement(
            title=title,
            body=body,
            level="info",
            is_published=True,
        )
        db.add(ann)
        await db.commit()
    except Exception as e:
        log.warning("upgrade.announcement.failed", error=str(e))


async def run_upgrade(db, user, source: str = "git", payload: dict | None = None,
                      dry_run: bool = False, rollback_from_id: int | None = None,
                      notes: str | None = None) -> UpgradeRun:
    """执行升级：git pull + alembic + 提示重启。"""
    payload = payload or {}
    async with _RUNNING_LOCK:
        from_version = await _git_current_version()
        from_sha = await _git_current_sha()

        run = UpgradeRun(
            mode="core",
            source="git",
            channel=payload.get("channel", "stable"),
            from_version=from_version,
            to_version="unknown",
            status="pending",
            operator_id=user.id if user else None,
            rollback_from_id=rollback_from_id,
            notes=notes,
            pkg_path=from_sha,  # 记录回滚点
        )
        db.add(run)
        await db.commit()
        await db.refresh(run)

        if dry_run:
            await _append_log(run, db, "== dry-run 预演 ==")
            await _append_log(run, db, f"  当前版本：{from_version} ({from_sha})")
            ok, msg = await _git_fetch_origin()
            if ok:
                commits = await _git_new_commits()
                await _append_log(run, db, f"  远程有 {len(commits)} 个新提交：")
                for c in commits[:20]:
                    await _append_log(run, db, f"    {c['sha']} {c['date']} {c['message']}")
            else:
                await _append_log(run, db, f"  fetch 失败：{msg}")
            # 预演也把「要不要装依赖、要不要重建前端」算出来：
            # 这两步耗时差一个量级（几秒 vs 一分多钟），提前知道才好安排停机窗口。
            will_pip = will_fe = "未知（fetch 失败）"
            if ok:
                code, req_out, _ = await _git(
                    "diff", "--name-only", "HEAD", "origin/main", "--", "backend/requirements.txt",
                )
                will_pip = "是" if (code == 0 and req_out.strip()) else "否"
                code, fe_out, _ = await _git(
                    "diff", "--name-only", "HEAD", "origin/main", "--", "frontend/", "docs/",
                )
                will_fe = "是" if (code == 0 and fe_out.strip()) else "否"
            await _append_log(run, db, "  将执行：git pull --ff-only → alembic upgrade heads → 提示手动重启")
            await _append_log(run, db, f"    依赖安装：{will_pip}（backend/requirements.txt 是否有变更）")
            await _append_log(run, db, f"    前端重建：{will_fe}（frontend/ 是否有变更）")
            run.status = "success"
            await db.commit()
            return run

        run.status = "running"
        run.started_at = datetime.now(UTC)
        await db.commit()

        try:
            await _append_log(run, db, "=== 开始 git 升级 ===")
            await _append_log(run, db, f"  当前：{from_version} ({from_sha})")

            # 1. 检查工作区干净
            clean, clean_msg = await _git_status_clean()
            if not clean:
                raise RuntimeError("git 工作区不干净，请先提交或 stash 本地改动：\n" + clean_msg)
            await _append_log(run, db, "  ✓ 工作区干净")

            # 2. fetch
            ok, msg = await _git_fetch_origin()
            if not ok:
                raise RuntimeError(msg)
            await _append_log(run, db, "  ✓ git fetch origin/main")

            # 3. 检查有没有新提交
            commits = await _git_new_commits()
            if not commits:
                await _append_log(run, db, "  已是最新，无需升级")
                run.to_version = from_version
                run.status = "success"
                run.finished_at = datetime.now(UTC)
                await db.commit()
                return run

            await _append_log(run, db, f"  待更新 {len(commits)} 个提交：")
            for c in commits[:30]:
                await _append_log(run, db, f"    {c['sha']} {c['date']} {c['message']}")

            # 4. 备份数据库
            backup_path = await _do_db_backup(run, db)
            if backup_path:
                run.backup_path = backup_path
                await db.commit()

            # 5. git pull
            await _append_log(run, db, "▸ git pull --ff-only origin main")
            ok, msg = await _git_pull_fast_forward()
            if not ok:
                raise RuntimeError(f"git pull 失败：{msg}")
            for line in msg.split("\n")[-10:]:
                if line.strip():
                    await _append_log(run, db, "  " + line.strip())
            await _append_log(run, db, "  ✓ 代码已更新")

            # 6. 依赖：只在 requirements.txt 有变更时装
            #
            # 此处 HEAD 已是新版本，所以拿 from_sha 对 HEAD 比。
            # 没变更就不碰依赖 —— 少一次网络往返，也少一次「本来好的环境被装坏」的机会。
            req_changed = False
            if from_sha:
                code, req_out, _ = await _git(
                    "diff", "--name-only", from_sha, "HEAD", "--", "backend/requirements.txt",
                )
                req_changed = code == 0 and bool(req_out.strip())
            if req_changed:
                pip_ok, _ = await _pip_install(run, db)
                if not pip_ok:
                    raise RuntimeError("依赖安装失败，请查看日志（已留依赖快照，可据此恢复）")
            else:
                await _append_log(run, db, "  - backend/requirements.txt 无变更，跳过 pip install")

            # 7. alembic 迁移
            mig_ok, _ = await _alembic_upgrade(run, db)
            if not mig_ok:
                raise RuntimeError("数据库迁移失败，请查看日志")

            # 8. 读取新版本
            to_version = await _git_current_version()
            to_sha = await _git_current_sha()
            run.to_version = to_version

            # 9. 前端：dist 是未跟踪产物，git pull 不会更新它，必须自己重建
            await _build_frontends(run, db, from_sha, to_sha)

            await _append_log(run, db, f"✓ 升级完成：{from_version} ({from_sha[:8] if from_sha else '?'}) → {to_version} ({to_sha[:8] if to_sha else '?'})")

            # 10. 提示手动重启
            await _append_log(run, db, "")
            await _append_log(run, db, "════════════════════════════════════════")
            await _append_log(run, db, "⚠ 升级已执行（代码 → 依赖 → 数据库 → 前端产物），请手动重启后端服务：")
            await _append_log(run, db, "  - 宝塔面板：重启 Python 项目 / Gunicorn")
            await _append_log(run, db, "  - systemd：systemctl restart cenkor-admin")
            await _append_log(run, db, "  - Docker：docker compose restart backend")
            await _append_log(run, db, "════════════════════════════════════════")

            run.status = "success"
            run.finished_at = datetime.now(UTC)
            if run.started_at:
                run.duration_ms = int((run.finished_at - run.started_at).total_seconds() * 1000)
            await db.commit()

            # 发公告
            try:
                await _publish_announcement(db, run, run.notes, user)
            except Exception as pub_exc:
                log.warning("upgrade.announcement.failed", error=str(pub_exc))

        except Exception as exc:
            run.error = type(exc).__name__ + ": " + str(exc)
            await _append_log(run, db, f"✗ 升级失败：{exc}")
            await db.commit()

            # 尝试 git 回滚到旧 sha
            if from_sha:
                try:
                    await _append_log(run, db, f"▸ 自动回滚 git 到 {from_sha[:8]}")
                    ok, msg = await _git_reset_hard(from_sha)
                    if ok:
                        await _append_log(run, db, "  ✓ git 已回滚")
                        # 迁移也尝试回滚？不自动 downgrade，太危险
                        await _append_log(run, db, "  ⚠ 数据库迁移未自动回滚，请检查备份")
                    else:
                        await _append_log(run, db, f"  ✗ git 回滚失败：{msg}")
                        run.status = "failed"
                        await db.commit()
                        return run
                except Exception as rexc:
                    await _append_log(run, db, f"  ✗ 自动回滚异常：{rexc}")
                    run.status = "failed"
                    await db.commit()
                    return run

            run.status = "rolled_back"
            run.finished_at = datetime.now(UTC)
            if run.started_at:
                run.duration_ms = int((run.finished_at - run.started_at).total_seconds() * 1000)
            await db.commit()

        await db.refresh(run)
        return run


async def manual_rollback(db, user, run_id: int) -> UpgradeRun:
    """手动回滚到指定 run 的 from_version。"""
    target = await db.get(UpgradeRun, run_id)
    if target is None:
        raise RuntimeError("升级记录不存在")

    async with _RUNNING_LOCK:
        # target.pkg_path 记录的是 from_sha
        old_sha = target.pkg_path
        if not old_sha or len(old_sha) < 7:
            raise RuntimeError("该记录没有有效的回滚点（pkg_path 为空）")

        run = UpgradeRun(
            mode="core",
            source="git",
            channel="stable",
            from_version=await _git_current_version(),
            to_version=old_sha[:8],
            status="running",
            operator_id=user.id if user else None,
            rollback_from_id=run_id,
            notes=f"手动回滚到 {old_sha[:8]}",
        )
        db.add(run)
        await db.commit()
        await db.refresh(run)

        try:
            await _append_log(run, db, f"=== 手动回滚到 {old_sha} ===")

            ok, msg = await _git_reset_hard(old_sha)
            if not ok:
                raise RuntimeError(f"git reset --hard 失败：{msg}")
            await _append_log(run, db, "  ✓ git 已回滚")

            await _append_log(run, db, "")
            await _append_log(run, db, "⚠ 请手动重启后端服务使回滚生效")

            run.status = "success"
            run.to_version = await _git_current_version()
        except Exception as exc:
            run.error = str(exc)
            run.status = "failed"
            await _append_log(run, db, f"✗ 回滚失败：{exc}")

        run.finished_at = datetime.now(UTC)
        if run.started_at:
            run.duration_ms = int((run.finished_at - run.started_at).total_seconds() * 1000)
        await db.commit()
        await db.refresh(run)
        return run
