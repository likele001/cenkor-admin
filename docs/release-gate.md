# 发版门禁（Release Gate）

打 tag 之后，**先把该跑的全跑一遍，全过了才产出可交付物**。

这份文档说明：为什么要有这道闸、它拦什么、被拦了怎么办、以及本机怎么提前验。

---

## 一、一句话说清

```
push tag v*  →  gate（复用整个 CI）  →  Preflight（版本声明）  →  Core Package / Docker 镜像  →  GitHub Release
                    ↑
              这里不过，后面一个都不做：不打包、不推镜像、不建 Release
```

---

## 二、为什么加这道闸

### 事故：v0.7.0 首次打 tag，带着 lint 错误差点发出去

2026-12-03 发 v0.7.0：

1. 代码推 `main`，CI 跑起来 —— **Lint 步骤红了**，`ruff` 报 15 个问题
   （9 处文件末尾缺换行、3 处导入未排序、2 个未使用导入、1 处 `__all__` 未排序）。
2. 同时打了 tag `v0.7.0`，触发 `release.yml`。
3. **`release.yml` 当时只校验三件事**：`tag ↔ VERSION ↔ release.json` 版本声明一致。
   它**不跑 lint、不跑测试、不看 CI 结果**。
4. 于是它照常打包核心包、构建多架构镜像、准备建 Release。

是人工发现 CI 红了、手动取消那次 Release 运行，才没发出一个有 lint 问题的版本。
（取消时镜像已经构建到 arm64 的 `vue-tsc` 那一步，日志停在
`The operation was canceled.` —— 那不是构建失败，是主动取消。）

### 根因

**两条流水线各跑各的，互不知情。**

- `ci.yml`（push 到 main 触发）：管代码质量。
- `release.yml`（push tag 触发）：管打包发版。

打 tag 时如果 CI 还没跑完或者已经红了，`release.yml` 一无所知 ——
它只看版本号对不对。**版本号对 ≠ 代码对。**

### 为什么当时没发现

因为在这之前每次发版恰好 CI 都是绿的，或者人正好盯着。
这类问题通常不会暴露：它只在「代码有问题 + 打了 tag」同时发生时出现，
而这时你想要恰恰是有人拦住你。

---

## 三、现在怎么拦

### 3.1 `gate` job：直接复用 ci.yml，不抄检查项

```yaml
# .github/workflows/release.yml
gate:
  name: Gate (reuse CI)
  uses: ./.github/workflows/ci.yml
  permissions:
    contents: read
```

配合 `ci.yml` 里新增的 `workflow_call:` 触发器。

**关键决定：复用而不是复制。**

如果在这里把 lint / 测试 / 迁移检查再抄一遍，就会出现两份真相 ——
以后 CI 加了新门禁（比如又发现一类漂移要查），发版这边不会跟着加，
闸门慢慢就失效了。用 `uses:` 调同一个文件，检查项**永远只有一处定义**。

### 3.2 依赖链：绕不过去

```
gate ──> meta ──> core-package ──┐
              └─> docker ────────┴─> github-release
```

- `meta`（Preflight，校验版本声明）`needs: [gate]`
- `core-package`、`docker` 都 `needs: meta`
- `github-release` 显式写 `needs: [gate, meta, core-package, docker]`

最后一条是刻意的冗余：依赖链已经覆盖了，但 Release 是**对外可见**的那一步，
显式列一次，以后有人给 `meta` 加 `if: always()` 之类也不至于把闸门绕过去。

**gate 失败时**：`meta` 不启动 → 打包不启动 → 镜像不启动 → Release 不建。
一个字节都不会发出去。

### 3.3 实测验证：这道闸真的拦得住

配置写完不能只看 YAML 对不对，得让它真拦一次。下面是 2026-12-03 做的实测。

**做法**：在临时分支上往 `backend/src/cenkor_admin/__init__.py` 故意注入
3 个 ruff 错误（重复导入 `os`/`sys`、未使用变量），打一个测试 tag
`v0.0.0-gateverify` 推上去，看 Release workflow 怎么反应。测完把分支和
tag 都删掉，未合并进 main。

**结果**（run `47050786199`）：

```
Gate (reuse CI) / Backend (PostgreSQL)        → failure
Gate (reuse CI) / Frontend (lock 一致性)       → success
Gate (reuse CI) / Frontend (Vue) (portal-web)  → success
Gate (reuse CI) / Frontend (Vue) (admin-web)   → success
Gate (reuse CI) / Integration                  → skipped
Core Package                                   → skipped
Preflight                                      → skipped
Docker Images (multi-arch)                     → skipped
GitHub Release                                 → skipped
```

> 注：这份记录是 2026-12-03 当时的样子。此后 `portal-web`（商店前台）已
> 作为私有资产退出开源仓库，CI 的 frontend matrix 只剩 `[admin-web]`，
> 上面那行 `(portal-web)` 不会再出现。保留原样以存证当次实测。

Backend job 内部的步骤状态，正是期望的样子：

```
6. 依赖一致性检查                success
7. Lint                         failure   ← 拦在这里
8. Type check                   skipped
9. 迁移图自检                    skipped
10. Init DB & Run migrations    skipped
11. ORM ↔ 迁移 漂移检查          skipped
12. Run tests                   skipped
```

**结论**：Lint 一红，该 job 后续 6 步立即 skipped；依赖 gate 的 4 个下游
job（Preflight / Core Package / Docker / GitHub Release）全部 skipped ——
没有构建核心包、没有推多架构镜像、没有创建 Release。

对比 v0.7.0 那次：同样是 lint 错误，但 Release workflow 从头跑到尾，
把镜像推上了 ghcr.io、把 Release 建了出来，靠人工发现才取消。

三点补充说明：

- **Integration 的 skipped 是正常的**。给它放开了 tag 判定（见 3.5），
  但它 `needs: [backend, frontend, frontend-lock]`，backend 失败它就不启动。
  想确认 `if` 在 tag 下确实生效，得等一次 gate 全绿的 tag 运行。
- **gate 内部是并行跑的**（backend / 两个前端 / lock 各自独立），
  所以 lint 失败不会阻止前端那三个 job 跑完 —— 它们本来就互不依赖，
  并行反而更快暴露全部问题。
- **测试 tag 的名字不要用 `v<数字>` 形式**。这里用 `v0.0.0-gateverify`
  是因为 `v*` 才会触发 release.yml；但它同时也会触发「push tag」类检查。
  测完务必删掉远端 tag，否则仓库里会留一个指向废弃提交的版本号。删除命令：

  ```bash
  git push origin --delete v0.0.0-gateverify
  git tag -d v0.0.0-gateverify
  ```

### 3.4 gate 具体跑哪些检查

完全等于 `ci.yml`，即：

| 检查 | 拦什么 |
|------|--------|
| 依赖一致性 `pip check` | requirements.txt 里互相矛盾的包（pip 不报错只挑一个装） |
| **Lint `ruff check .`** | 格式、未使用导入、导入顺序等 —— **v0.7.0 就栽在这** |
| Type check `mypy` | 软检查（`\|\| true`），不阻塞，属既有约定 |
| 迁移图自检 | 断链、重复 revision、多 head |
| Init DB & Run migrations | 迁移能不能真的在空库跑完 |
| **ORM ↔ 迁移漂移** | ORM 有表/列、迁移没建（这类 alembic 不报错、测试测不到） |
| 后端测试 | pytest（排除需真服务的集成测试，与 CI 同口径） |
| 前端 type check + build | admin-web（`portal-web` 已退出开源仓库，matrix 只剩 admin-web） |
| 前端 lock 一致性 | 某个 workspace 改依赖把别的 workspace 的 lock 记录删掉 |

### 3.5 顺手修的：`integration` job 在发版时被跳过

`ci.yml` 的 `integration` job 原本是 `if: github.ref == 'refs/heads/main'`。
被 release.yml 当 called workflow 调时，ref 是 `refs/tags/v0.7.0`，
这个 job 会 **skipped** —— 发版那次反而少了这道确认。

`skipped` 不会让 gate 失败，但「发版时不验」说不过去，已改成：

```yaml
if: github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/v')
```

---

## 四、被拦住了怎么办

### 4.1 看哪一步红了

Actions 页面 → 那次 Release 运行 → 点 **Gate (reuse CI)** job，
它展开后是 ci.yml 的全部 job，红的那个会直接标出来。

### 4.2 常见情况及处理

| 红的步骤 | 典型原因 | 处理 |
|---|---|---|
| Lint | 提交前没跑 ruff | `cd backend && ruff check . --fix`，提交，**删 tag 重打** |
| 迁移图 | 多个 head / 断链 | 看 `scripts/check-migration-graph.py` 输出，补 merge 或修 `down_revision` |
| Init DB & Run migrations | 迁移本身有错 | 本地空库跑一遍 `alembic upgrade head`，看报错 |
| ORM ↔ 迁移漂移 | 加了模型没加迁移 | 补迁移（这是最容易被漏的一类，见 `docs/migrations.md`） |
| 后端测试 | 真挂了 | 本地 `pytest` 复现 |
| 前端构建 | 类型错误 / 构建失败 | 本地 `npm run build` |

### 4.3 修完必须重打 tag

**这是最容易错的一步。** gate 检查的是 **tag 指向的那个提交**。
你在 `main` 上修好代码、推上去，**tag 还指着旧提交**，重跑只会再红一次。

```bash
# 1. 修代码、提交
git add -A && git commit -m "fix: ..."

# 2. 删掉旧 tag（本地 + 远端）
git tag -d v0.7.0
git push origin :refs/tags/v0.7.0

# 3. 在新提交上重打
git tag v0.7.0
git push && git push --tags
```

> ⚠️ **必须在 Release 还没建出来之前做。** 一旦 Release 已经发布，
> 改 tag 会让已发布的版本和 tag 内容对不上。这时正确的做法是
> **发一个新补丁版本**（如 v0.7.1），而不是改 v0.7.0 的 tag。

### 4.4 千万别做的事

- ❌ **加 `continue-on-error: true` 让 gate 变绿** —— 那等于把闸门拆了。
  软检查（mypy）是既有约定，其余一律硬拦。
- ❌ **先建 Release 再补修复** —— 用户会拿到有问题的包。
- ❌ **手动跑 `build-multiarch.sh` 绕过 gate** —— 镜像上没有 gate 的印记，
  出了问题无法追溯。

---

## 五、本机提前验（省一轮 CI）

CI 跑一轮要十几分钟（gate 约 5 分钟 + Docker arm64 约 15 分钟）。
打 tag 前先在本地跑一遍，能省掉「CI 红了→改→重打 tag→再等」的循环。

```bash
bash scripts/preflight-release.sh              # 全部 8 项
bash scripts/preflight-release.sh --quick      # 跳过前端构建（只改后端时用）
bash scripts/preflight-release.sh --tag v0.7.1 # 顺便校验 tag 与 VERSION 一致、工作区干净
```

八项检查与 CI 门禁逐条对应：

1. 版本声明一致（`VERSION` ↔ `release.json`，给了 `--tag` 再校验 tag）
2. `ruff check .`
3. 迁移图（`--tracked-only`，公开仓库视图）
4. 空库全量迁移（**建独立临时库 `<db>_preflight`，跑完即删，绝不动开发库**）
5. ORM ↔ 迁移漂移（对着上一步那个刚迁移完的临时库比）
6. 后端测试（与 CI 同口径）
7. 前端构建（admin-web；`portal-web` 是私有资产，本机有目录才构建）
8. 前端 lock 一致性

### 5.1 本机验时两处会「误报」（第三处是已修的 bug）

**① 漂移检查报一堆 MISSING_TABLE**

本机挂着闭源应用（`erp` / `crm` / `mes` / `workflow` / `payment` / `tickets` 等，
在 `closed/` 和 `.gitignore` 里），于是：

- ORM metadata 会加载**闭源应用的模型**（本机 227 张表）
- 空库只跑了**公开迁移链**建出的表（130 张）
- 差集就是闭源应用的表 —— 它们的表结构走各自的 `schema.sql` 或闭源迁移，
  与公开仓库视图无关

CI 里没有闭源代码，两边天然同视图，**那一步的 CI 结果才是有效的门禁**。
脚本检测到本机有闭源应用时会把这一项降级为警告（不判失败），并列出缺失的表
供你肉眼确认「确实都是闭源的」。

**② 前端 `vue-tsc` 报 `isTypeAssertionExpression is not defined`**

本机的 `typescript@5.4.2` 与 `@vue/language-core@3.3.14` 不兼容，是**既有工具链问题**，
CI 里正常。脚本会单独提示，可以用 `cd frontend/admin-web && npx vite build`
绕过类型检查验证构建本身。

脚本对此的策略是「`vite build` 硬门禁 + `vue-tsc` 软检查」：vite build
不过就判失败（它才真正抓语法/导入/引用错误）；vue-tsc 只有在报出**上面这两种
已知模式**时才降级为警告，其它类型错误仍然判失败，不让它变成万能豁免。

**③ 脚本自身的一个 bug（已修，记录在此备查）**

预检脚本第一版里用 `echo "$X" | grep -q PATTERN` 判断输出中是否含某段文字。
这在开了 `set -o pipefail` 的脚本里**会反转判定**：

- `grep -q` 匹配到就立即退出并关闭读端
- 上游 `echo` 若还没写完（输出超过 Linux 管道缓冲 64KB），收到 `SIGPIPE`(141)
- `pipefail` 把整条管道判为非 0 → 「匹配到了」反而进失败分支

实测阈值（bgserver 上跑的对照实验）：

| 输出大小 | `grep -q` 退出码 | 判定 |
|---|---|---|
| 460 B | 0 | 正确 |
| 9.7 KB | 0 | 正确 |
| 97 KB | 141 | **反转** |
| 980 KB | 141 | **反转** |

阴险之处：ruff **全绿**时输出只有一行，旧写法碰巧正确；一旦 ruff 真报了几十条
错误（输出变长），反而判成通过 —— **恰好在真有问题时失灵**。而且交互式 shell
通常没开 `pipefail`，手工敲同样的命令永远复现不出来。

现在全部改成 `case "$X" in *PATTERN*)` 直接匹配变量，不经过管道。

### 5.2 本机怎么验「公开视图」（可选）

想在本地跑出和 CI 一样干净的漂移检查，要构造一个**只含 git 跟踪文件**的树：

```bash
# 1. 导出 tracked 快照（不含未跟踪文件、不含 closed/）
rm -rf /tmp/wt_tracked && mkdir -p /tmp/wt_tracked
git archive HEAD | tar -x -C /tmp/wt_tracked

# 2. 把本次未提交的改动叠上去（如果有）
git diff --name-only | while read f; do
  mkdir -p "/tmp/wt_tracked/$(dirname "$f")" && cp "$f" "/tmp/wt_tracked/$f"
done

# 3. 在这个快照上建空库 + 迁移 + 漂移检查
#    注意用 CENKOR_DATABASE_URL 指到临时库
```

快照里的 `apps/` 只有公开应用，ORM 视图与迁移视图一致，检查才会 PASS。

> 这一步是排查用的，不是每次发版必做 —— 正常情况下直接信 CI 的结果。

---

## 六、手动发版怎么办

如果因为账单锁定等原因不能用 Actions，走 `docs/upgrade.md` §四的「手动发版」，
**但门禁不能跳**：先本地跑 `preflight-release.sh` 全绿，再手动打包推镜像。
手动流程里没有 CI 帮你挡，这个脚本就是你唯一的闸。

---

## 七、相关文件

| 文件 | 作用 |
|------|------|
| `.github/workflows/ci.yml` | 门禁的唯一真相；含 `workflow_call` 供 release 复用 |
| `.github/workflows/release.yml` | `gate` job 调 ci.yml；gate 不过则全链不启动 |
| `scripts/preflight-release.sh` | 本机预检，8 项与 CI 逐条对应 |
| `scripts/release.sh` | 抬版本号 + 同步 `release.json` |
| `docs/upgrade.md` | 发版与升级流程（维护者视角） |
| `docs/packaging.md` | 打包产物与交付自检 |
| `docs/migrations.md` | 迁移规则（漂移检查相关的背景） |

---

## 八、验证记录

| 日期 | 内容 | 结果 |
|------|------|------|
| 2026-12-03 | 本机预检 `--quick` 全项 | 版本一致 / ruff 绿 / 迁移图 70 文件单 head / 空库 130 表 / 测试 178 passed / lock 一致 |
| 2026-12-03 | 本机预检完整（含前端） | admin-web `vite build` 19.43s 通过；vue-tsc 报既有环境错误已降级 |
| 2026-12-03 | `case` 判定双向测试（10 项） | 该通过的通过、该失败的失败 |
| 2026-12-03 | `grep -q` + `pipefail` 阈值实验 | 9.7 KB 正常 / 97 KB 反转，证实 bug 成立 |
| 2026-12-03 | **真拦实测**：注入 3 个 ruff 错误打 tag `v0.0.0-gateverify` | gate 第 7 步 Lint failure → 后续 12 步 skipped → 4 个下游 job skipped，未推镜像、未建 Release |
| 2026-12-03 | 清理测试现场 | 远端/本地 tag 与分支均已删除，main 无残留 |