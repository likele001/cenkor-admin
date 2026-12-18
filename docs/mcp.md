# MCP 接入指南

Mosaic CMS 内置 MCP（Model Context Protocol）服务端，让 Claude Desktop、Cursor、
或任何自研 Agent **直接读写内容**，不用写一行胶水代码。

---

## 一、它能做什么

装上之后，你可以直接对 Agent 说：

> 「帮我在客户案例库里找三个新能源行业、节能率 30% 以上的案例，整理成对比表」

> 「照这份会议纪要，给 news 内容类型起草一篇新闻稿，然后翻译成英文」

Agent 会自己调 `cms_search_content`、`cms_get_entry`、`cms_create_entry`、`cms_translate_entry`
完成整件事。

---

## 二、18 个工具

> 基线：v0.8.6。10 → 18：新增栏目、产品、媒体、站点配置 6 个只读工具，
> 以及删除 / 恢复 2 个带确认词的破坏性工具。权限：`cms:entries:read` / `cms:entries:write`。

**只读（10 个，`cms:entries:read`）**

| 工具 | 说明 |
|---|---|
| `cms_list_content_types` | 列出所有内容模型（key / 名称 / 字段数）。不确定有哪些内容时先调它 |
| `cms_describe_content_type` | 查看某模型完整字段定义；创建条目前必须先调 |
| `cms_search_content` | **语义检索**，自然语言找内容，按相关度排序 |
| `cms_get_entry` | 按 id / slug 取单条内容全文与自定义字段 |
| `cms_list_categories` | 列出栏目（可按内容类型过滤），含父级 / slug / 状态 / 排序 |
| `cms_get_category` | 按 id / slug 取单个栏目详情（简介 + SEO 配置） |
| `cms_list_products` | 列出产品（可按产品线 `line` 过滤） |
| `cms_get_product` | 按 id / slug 取产品完整详情（简介 / 特性 / 链接 / SEO） |
| `cms_list_media` | 列媒体库素材（可按 MIME 前缀如 `image/` 过滤），含 URL / 尺寸 / ALT |
| `cms_get_site_config` | 按 key 读取站点配置 KV（品牌名 / SEO 默认值 / 联系方式） |

**写操作（8 个，`cms:entries:write`）**

| 工具 | 说明 |
|---|---|
| `cms_create_content_type` | 自然语言建模型，默认只出草案，`confirm=true` 才落库 |
| `cms_ai_draft_entry` | AI 起草内容（不落库），返回草稿 JSON |
| `cms_create_entry` | 新建内容（**只能是 draft**），发布另调 `cms_publish_entry` |
| `cms_update_entry` | 更新字段，`content` / `custom_fields` / `seo` 与现值**合并**，非整体替换 |
| `cms_translate_entry` | AI 翻译到指定语言，译文以草稿存入 |
| `cms_publish_entry` | 发布草稿，需带 `confirm="同意发布"` |
| `cms_delete_entry` | 软删除（**破坏性**），需带 `confirm="同意删除"`，可用 restore 恢复 |
| `cms_restore_entry` | 恢复软删条目（**破坏性**），需带 `confirm="同意恢复"` |

**资源（resources）**：两类

- 每个内容类型以 `cms://content-types/<key>` 暴露，Agent 可像读文件一样加载 schema；
- **AI 接入指南** `guide://<主题>`（v0.8.6 新增）：`guide://index`（目录，先读这个）、
  `content-types`、`entries`（生命周期 / 状态机 / 发布确认）、`taxonomy`（栏目 / 产品 / 媒体 / 站点）、
  `seo`、`safety`（只读锁 / 破坏性操作确认词 / 错误语义）。

指南按主题**按需加载**，不一次性把全量 schema 塞进上下文；内容模型的真实字段仍由
`cms_list_content_types` / `cms_describe_content_type` 实时从库里读，避免指南与数据模型漂移。

**安全设计**：
- 读操作开放，写操作受 `MCP_ALLOW_WRITE` 开关控制，且逐工具校验 `perm` 权限
- `cms_create_content_type` 默认只返回草案，不会因为 Agent 一句话就把库结构改了
- `cms_create_entry` 强制 `status=draft`，Agent 无法直接发布
- 对外可见 / 破坏性动作（发布 / 删除 / 恢复）必须带**中文确认词**，缺词直接返回参数错误
- 权限校验失败返回可读文本而非 500，Agent 能自己调整策略

---

## 三、配置

### 3.1 服务端（必做）

在 `backend/.env` 里设置密钥：

```env
MCP_ENABLED=true
MCP_API_KEY=<随机长串，建议 openssl rand -hex 24>
MCP_ALLOW_WRITE=true      # 想给 Agent 只读权限就设 false
```

重启后端生效。

> 密钥生成：`openssl rand -hex 24`
> **不要把密钥提交进 git**，`.env` 已在 `.gitignore` 内。

### 3.2 方式一：HTTP（远程 / 生产环境）

端点：`https://<你的域名>/api/v1/cms/mcp`

**Claude Desktop / Cursor 等支持 HTTP 传输的客户端**：

```json
{
  "mcpServers": {
    "mosaic-cms": {
      "type": "http",
      "url": "https://your-domain.com/api/v1/cms/mcp",
      "headers": {
        "X-MCP-Key": "<你的 MCP_API_KEY>"
      }
    }
  }
}
```

也支持 `Authorization: Bearer <key>`，两种写法等价。

### 3.3 方式二：stdio（本机直连数据库）

适合本地开发、或不想把 MCP 端点暴露到公网。

```json
{
  "mcpServers": {
    "mosaic-cms": {
      "command": "/www/server/pyporject_evn/cenkor/bin/python",
      "args": ["-m", "cenkor_admin.apps.cms.mcp.stdio"],
      "env": {
        "PYTHONPATH": "/www/wwwroot/cenkor-admin/backend/src",
        "AI_ENABLED": "true",
        "AI_API_KEY": "<你的模型密钥>"
      }
    }
  }
}
```

> stdio 模式下进程直接读 `backend/.env`，数据库连接、AI 配置都从那里取。

---

## 四、手工验证

不用客户端，用 curl 就能确认端点活着：

```bash
KEY="你的 MCP_API_KEY"

# 1. 握手
curl -s https://your-domain.com/api/v1/cms/mcp \
  -H "X-MCP-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize",
       "params":{"protocolVersion":"2025-06-18","capabilities":{},
                 "clientInfo":{"name":"curl","version":"1"}}}' | jq .

# 2. 看有哪些内容模型
curl -s https://your-domain.com/api/v1/cms/mcp \
  -H "X-MCP-Key: $KEY" -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/call",
       "params":{"name":"cms_list_content_types","arguments":{}}}' | jq -r '.result.content[0].text'
```

期望：第一步返回 `protocolVersion` 与 `serverInfo.name = mosaic-cms`；
第二步返回内容类型 JSON 数组。

---

## 五、协议支持范围

| 方法 | 支持 |
|---|---|
| `initialize` | ✅ 版本协商（2025-06-18 / 2025-03-26 / 2024-11-05） |
| `notifications/initialized` | ✅ 返回 202，无 body（符合规范） |
| `ping` | ✅ |
| `tools/list` / `tools/call` | ✅ |
| `resources/list` / `resources/read` | ✅ |
| `prompts/list` | ✅ 返回空列表 |
| JSON-RPC 批量请求 | ✅ |
| 错误码 | ✅ 标准 -32700 / -32600 / -32601 / -32602 / -32603；业务 -32001（权限不足 / 写操作被禁用）、-32004（资源不存在，对齐 404） |

`tools/call` 的业务错误同时回带稳定 `code`（新版客户端可读码判断），
并保留 `isError` 字段兼容老客户端；错误文本统一脱敏后再返回。

---

## 六、常见问题

**Q：返回 `MCP 未配置密钥`**
`.env` 里 `MCP_API_KEY` 为空。填上并重启后端。

**Q：返回 `MCP 密钥无效`**
请求头没带或带了错的。检查 `X-MCP-Key` / `Authorization: Bearer`。

**Q：`cms_search_content` 报「AI 未配置」**
语义检索依赖 embedding 接口，需要配 `AI_ENABLED=true` + `AI_API_KEY`。
没配时其余工具（列表、取详情、建条目）仍可用。

**Q：Agent 建了模型但没生效**
`cms_create_content_type` 默认只返回草案。确认无误后带 `"confirm": true` 再调一次。

**Q：想让 Agent 只读，不给写权限**
`.env` 设 `MCP_ALLOW_WRITE=false`，写工具会返回「MCP 写操作已被禁用」（错误码 -32001）。

**Q：Agent 上下文不够，工具 schema 太长**
先读 `guide://index` 拿主题目录，再按主题读 `guide://entries` 等单个指南，
不要一次性下发全量说明。字段定义仍以 `cms_describe_content_type` 的实时结果为准。

**Q：发布 / 删除被拒**
这三个动作必须带中文确认词原文：`cms_publish_entry` 用 `"confirm": "同意发布"`、
`cms_delete_entry` 用 `"同意删除"`、`cms_restore_entry` 用 `"同意恢复"`。
`confirm=true` 只对 `cms_create_content_type` 有效，别混用。
