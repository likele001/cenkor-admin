# AI 能力进阶：服务商轮换 · 天翼星辰 · 改写缓存

> 基线：v0.8.6（2026-12-18）。配置入口：后台「CMS → AI 设置」（`/cms/ai-settings`），仅管理员可见。
> 基础概念（服务商 / 能力绑定 / 密钥加密 / 配置优先级）先读 [ai-settings.md](ai-settings.md)，本文只讲进阶能力。

## 一、同能力多服务商轮换（cms_ai_routes）

一条能力可以挂多家服务商。表 `cms_ai_routes`：

| 字段 | 含义 |
|---|---|
| `capability` | 能力 key（`chat` / `vision` / `image` / `embedding` …） |
| `provider_id` | 指向 `cms_ai_providers.id` |
| `priority` | **小的先试**，默认 100 |
| `weight` | 仅在同 `priority` 档内按权重随机分摊，默认 1 |

排序由 `registry.py` 完成：**主绑定（`cms_ai_capabilities`）+ 轮换路由（`cms_ai_routes`）合并去重**，
先按 `priority` 升序分档，档内用 Efraimidis-Spirakis 加权随机（`u ** (1/weight)`）。

两种典型配法：

| 目标 | 主 | 备 | 说明 |
|---|---|---|---|
| **主备切换** | priority=100 | priority=200 | 主挂了才轮到备；备设 100 会变成「两家对半分流」，不是兜底 |
| **按比例分流** | 两家都 priority=100 | weight 3:1 | 同档内按权重分摊 |

**只有「暂时不可用」才切下一家**：429 限流、5xx、超时、连接中断。
密钥错误、参数非法等「确定性失败」直接报错，不会连累其它服务商白跑一遍。
客户端连接按服务商分别持有，切换时不复用上一家的连接池。

不配置轮换路由时行为与升级前一致，仍只用能力绑定里的那一家。

> ⚠️ `weight` 不是优先级。想做真主备，靠 `priority` 拉开档位（100 / 200）。

## 二、天翼 AI（星辰）接入

预设名「天翼 AI（星辰）」，一次填好视觉 / 生图 / 视频，只需再补密钥。

### 2.1 对话模型 Xing4.1-Preview

- 端点：`POST /v1/chat/completions`，**标准 OpenAI 兼容形状**，与视觉端点不同。
- 预设里 `paths.chat = "/v1/chat/completions"`，模型名 `Xing4.1-Preview`。
- Bearer 密钥 55 位；`extra_headers` 可填公网调用需要的自定义头（如 `X-APP-ID`）。

### 2.2 关闭深度思考（thinking）

天翼星辰默认开启深度思考，配图描述 / 图文识别会多烧几倍 token，长文档甚至把预算耗在思考上导致正文为空。

- `chat` 能力参数新增 `thinking`（布尔，白名单过滤）。
- 关闭后下发 `chat_template_kwargs: {"enable_thinking": false}`（流式 / 非流式两处都带）。
- 不设置则完全不带该字段——其它厂商不认识它，乱发会报错。
- 视觉能力同样是 `thinking` 开关，语义一致。

### 2.3 路径覆盖与自定义请求头

天翼视觉接口路径与通用写法不同：`/aipaas/mllm/v1/telemm30b/completions`。
服务商表单支持按能力填「路径覆盖」，`base_url` 仍只填到 `/v1`。

**注意**：路径覆盖的 key 是 `chat`——视觉调用也走 chat 形状，因此同一服务商的 chat 与视觉**共用一条路径覆盖**。
要让两家各用各的路径，请建两个服务商（例如一个专做视觉、一个专做对话）。

### 2.4 `response_format` 兜底

Xing4.1 要求 `response_format=json_object` 时 messages 里含 "json" 字样，否则返回 400。
`chat()` 在 json 模式下自动补一条兜底消息，调用方无需关心。

## 三、改写结果级缓存

**背景**：阿里百炼的前缀缓存按 1024 token 分块且有最小前缀门槛；改写输入仅约 700 token
（system 400~500 + 素材），永远够不到门槛——命中数全是 1024 整数倍正是这个门槛的指纹。

**做法**：在素材进入上游之前做结果级缓存。

- 键：`sha256(标题 + 截断后正文)`
- 命中：零上游请求，直接返回上次改写稿，响应 `from_cache=true`，耗时 0.00s
- 未命中：真实调用（实测首次 ~19s）→ 写入缓存
- 强制重写：接口带 `?force=1`，跳过缓存（实测 ~15s）

缓存表由公开迁移 `20261215_1100_rw_cache.py` 建立；自动采集管线走同一入口，自动受益。

## 四、稳定性细节

- 上游请求统一客户端标识并按服务商节流，降低被网关风控误拦的概率。
- 网关 403 区分「IP 风控」与「权限错误」：前者自动换下一家，后者直接报错。
- 日志与审计脱敏（`core/redact.py`）：敏感请求头、密钥字段、令牌文本统一打码后再落日志。

## 五、验收命令

```bash
# 服务商 / 轮换总览
curl -s http://127.0.0.1:8000/api/v1/cms/ai/overview

# 改写缓存实测（首次 vs 二次 vs force）
PGPASSWORD=... psql -h 127.0.0.1 -U cenkor -d cenkor -c '\\dt cms_collect_rewrite_cache'
```
