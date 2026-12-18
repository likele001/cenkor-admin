# 内容运营全景：埋点 · 效果 · 排期 · 发布 · GEO

> 基线：v0.8.6（2026-12-18）。这组能力分散在「数据分析」「AI 内容中心」「站点管理」「系统设置」多个菜单里，
> 本文按「写了什么 → 什么时候发 → 发了之后怎样」串成一条线。

## 一、流量埋点：所有页面自动注入

**以前的问题**：埋点脚本只写在个别主题（newsroom）里。换主题、装第三方主题包，
脚本就丢了，站点流量永远是 0，且不报错、不留日志。

**现在的做法**：埋点注入收敛到渲染出口 `render.py::render_page()` 的 `_with_tracking()`。
不论内置主题、磁盘主题还是兜底极简页，最终 HTML 都会被补上：

```html
<script src="/api/v1/public/track.js" data-site="{site_id}" defer></script>
```

- 幂等：HTML 里已含 `track.js` 就跳过，不重复注入。
- 位置：最后一个 `</body>` 之前；找不到则追加到末尾。
- 站点隔离：`data-site` 带当前站点 ID。

**数据链路**：

```
浏览器 track.js（相对路径）
  → sendBeacon(text/plain, CORS safelisted)
  → POST /api/v1/public/track
  → 按 slug 反查 entry_id
  → cms_track_events
  → 5 分钟节流聚合
  → cms_entry_stats_daily（按站点隔离）
```

> ⚠️ 服务器 nginx 必须用 `location ^~ /api/`（普通前缀会被静态正则 `~ .*\.(js|css)$` 抢走），
> 否则 `/api/v1/public/track.js` 会 404 被兜底成「页面不存在」HTML。详见 [nginx_proxy_rewrite.md](nginx_proxy_rewrite.md)。

看板：后台「数据分析」→ 各站只看自己的流量。

## 二、渠道指标与效果分析

渠道指标表 `cms_channel_metrics_daily`，按 `site_id` + `platform` + `stat_date` 落一行：

| 指标列 | 含义 |
|---|---|
| `impressions` / `views` / `clicks` | 曝光 / 浏览 / 点击 |
| `likes` / `comments` / `shares` / `saves` / `follows` | 互动 |
| `conversions` | 转化 |

`source` 区分 `manual`（人工录入）与其它来源；`external_url` + `job_id` 保留站外链接与任务溯源。
内容效果汇总、跳出判定与表现分基于这组数据计算，用于「内容体检 → 先看哪几篇」。

## 三、排期日历

入口：AI 内容中心 → 排期日历，接口 `GET /api/v1/cms/ai/calendar`。

日历**只读不改**，把已有内容的 `publish_at` 按日分组展示：

| 状态 | 归类 |
|---|---|
| 已删除 | `deleted` |
| 已过期 | `expired` |
| 定时未到点 | `future` |
| 已发布 | `published` |
| 草稿 | `draft` |

- 有 `scheduled_at` → 按排期自然日归格；
- 没有排期但有 `published_at` → 按发布日归格；
- 都没有 → 未排期草稿单独成桶，提醒安排。

改期仍在条目编辑页做；日历只是把时间轴摊开看。

## 四、发布状态机与回读校验

### 4.1 状态机（`state_machine.py`）

物化状态存在 `cms_entries.status`：

```
draft → pending_review → approved → published
              ↓              ↓            ↓
          rejected      (定时等待)    archived
```

- `draft` 草稿 / `pending_review` 待审核 / `approved` 审过待发 / `published` 已上线 /
  `rejected` 驳回 / `archived` 归档下线。
- **不允许跨级直跳**（如 `draft → published`），非法流转直接拒绝，不再产生「诡异中间态」。
- `future`（定时未到点）/ `expired`（已过期）/ `deleted`（软删）是**推导状态，不入库**，不参与迁移校验。

### 4.2 发布后回读（`readback.py`）

发布成功后做内部一致性复核，结果回写条目备注：

- 前台可见性、`status=published AND deleted_at IS NULL`；
- 时效窗口、标题正文、SEO 就位、能否生成前台路径。

**设计取舍**：走库内同口径复核，**不打外网 URL**。发布时序上静态站重建 / CDN 刷新可能未完成，
立刻打外网容易因缓存或部署延迟误判。回读保证「后台数据已达前台可见口径」，外网可达性交给后续 CDN 链路。

## 五、GEO 覆盖度体检

入口：AI 内容中心 → GEO 体检，接口 `GET /api/v1/cms/ai/geo-health`。

AI 答案引擎（豆包 / 文心 / 通义 / ChatGPT 等）引用一篇文章的前提，是文章里有
「能被直接复述的答案」。本模块不抓外网，只盘点站内已发布内容是否备齐四要素：

| 要素 | `seo.geo` 字段 | 分值 |
|---|---|---|
| 答案摘要 | `answer` | 40 |
| 问答对 | `faq`（≥2 条满分，1 条 15） | 30 |
| 关键实体 | `entities` | 15 |
| 引用提示 | `citation_hint` | 15 |

**分数只用于排序和定位缺口，不代表内容质量**——找到「能被 AI 直接拿走」的稿子还差哪块。

## 六、站点 AI 接入连接清单

接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/cms/sites/connections` | 各站点接入清单 |
| GET | `/api/v1/cms/sites/connections/export` | 导出 `.cenkor/sites.json` |
| PUT | `/api/v1/cms/sites/{id}/connection` | 更新接入元信息（环境 / 状态） |

**不变量**：清单与导出文件**绝不含真实密钥**，只给环境变量名 `token_env`（按 site key 生成，如 `CENKOR_<KEY>_MCP_TOKEN`）。
密钥只存运行环境变量。新 Agent 凭「清单 + 环境变量」即可连通，MCP 端点 `MCP_PATH = /api/v1/cms/mcp`。

每条站点记录包含 `site_id / key / name / kind / domain / token_env / mcp_endpoint / mcp_enabled`。

## 七、角色绑定站点

迁移 `20261218_1000_role_sites.py` 建表 `rbac_role_sites`：

| 列 | 说明 |
|---|---|
| `role_id` → `rbac_roles.id` | 角色（CASCADE） |
| `site_id` → `cms_sites.id` | 站点（CASCADE） |
| `UNIQUE(role_id, site_id)` | 不重复绑定 |

一个角色可被限定在指定站点集合内，配合会话级站点隔离：
数据查询自动过滤 + 写入自动打标。站点管理、跨站统计走**显式豁免**，不会误伤多站数据。
