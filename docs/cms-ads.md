# 广告位三层模型（坑位 · 创意 · 排期）

> 基线：v0.8.6（2026-12-18）。后台入口：左侧菜单「广告位」→ `/cms/ads`。

## 一、模型分层

| 层 | 表 | 说明 |
|---|---|---|
| 坑位 Slot | `cms_ad_slots` | 页面上的展示位置，以 `code` 标识（模板里按 code 取） |
| 创意 Creative | `cms_ad_creatives` | 坑位下的具体素材，含 HTML / 图片 / 链接 / 起止时间 |
| 排期 | 内嵌在创意 | 不是独立表，作为创意的字段存在 |

三层关系：**一个坑位挂多条创意，排期是创意自身的属性**。

## 二、后台操作

1. `/cms/ads` → 新建坑位：填 `code`（创建后不可改）、名称、尺寸、描述。
2. 进入某坑位 → 新建创意：填标题、类型、内容、跳转 URL、排期起止、权重。
3. 同坑位多条创意按权重排序，命中排期窗口的才参与展示。

> 创建坑位时 `code` 一旦保存不可修改——模板里已按 code 取数，改名等于让线上空白。

## 三、公开取用

公开接口（路由 `ads_public_router.py`）：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/ads` | 按坑位 `code` 取当前有效创意 |
| POST | `/ads/{creative_id}/impression` | 曝光上报 |
| POST | `/ads/{creative_id}/click` | 点击上报 |

公开返回**只含展示所需字段**（标题、类型、content、URL），不泄露曝光点击计数与创建人等后台字段。

## 四、素材安全：HTML 白名单净化

广告素材 HTML 由 `nh3` 按三层白名单净化：

- **标签白名单**：只放行安全标签，脚本 / iframe / 危险元素直接剥离；
- **属性白名单**：`on*` 事件属性一律去掉；
- **URL scheme 白名单**：`javascript:` / `data:` 等不做跳转。

落地页富媒体因此不再有脚本注入面。

## 五、当前状态

后端路由 `ads_router.py` / `ads_public_router.py` 已实现，数据表已随
`20261216_1000_ads.py` 建好，前端菜单（`AppLayout.vue` 的兜底入口）与
`/cms/ads`、`/cms/ads/:slotId/creatives` 两个页面已就绪。

✅ 路由已在 `api/v1/__init__.py` 完成注册（修复提交 `558cfed`）：

| 路由 | 挂载前缀 | 完整路径示例 |
|---|---|---|
| `ads_router`（管理，登录 + 站点守卫） | `/cms/ads` | `GET /api/v1/cms/ads/slots` |
| `ads_public_router`（匿名） | `/public` | `GET /api/v1/public/ads?code=home_carousel` |

未登录访问管理接口返回 401（非 404），带 token 返回 200。
