# 闭源应用的安装与迁移落盘

> 基线：v0.8.6（2026-12-18）。本文补充 [apps/development_guide.md](apps/development_guide.md) 与
> [market_ai_extensions.md](apps/market_ai_extensions.md) 未覆盖的「闭源应用」部分。
> 迁移整体规范见 [database-migrations.md](database-migrations.md) 与 [migrations.md](migrations.md)。

## 一、闭源应用走 `dev_method=platform`

商店提交应用时按交付目标分四类：

| dev_method | 包形态 | 安装目标 |
|---|---|---|
| `platform` | `manifest.py` + `__init__.py` | 平台内置应用（含闭源商业应用，如 mall） |
| `extension` | `manifest.json` | 产品扩展插件，热挂载到 MES 等实例 |
| `standalone` | 私有化整包 | 仅门户展示 / 售卖 |
| `theme` | `theme.json` + Jinja2 | 主题模板，装进 `cms_templates` |

闭源商业应用走 `platform`，包内闭源迁移放 `alembic/versions/closed/`（或 `crm/` / `erp/` / `mes/` / `collect/`）。

## 二、提交预检（platform）

`submit_app` 对 `platform` 包做静态校验，失败直接 400：

- 必须有 `manifest.py` 与 `__init__.py`；
- `manifest.key` 必须与提交的 `app_key` 一致；
- 每个 `router.py` **禁止 `from apps.` / `import apps.`**，必须写
  `from cenkor_admin.apps.<key> import models` 或 `from . import models`；
- manifest 字段校验、入口文件存在性检查。

这条禁令的原因：内部相对导入在平台包结构下找不到模块，装完即 500。

## 三、迁移落盘：两条互不相干的链

`_copy_migration_files()` 把 ZIP 里的 `alembic/versions/` 落到平台目录，按目录分流：

### 3.1 闭源迁移（子目录）

`closed/` / `crm/` / `erp/` / `mes/` / `collect/` 下的文件：

- **按目录原样落盘到平台同名目录**；
- **不改文件名、不改 `down_revision`、不改锚点**——闭源支线锚点固定在公开链上；
- 已存在的 revision 跳过，重复安装不报错。

> ⚠️ 闭源目录在 `.gitignore` 中，**不进入公开仓库**。更新规范见
> [database-migrations.md](database-migrations.md)：公开链单线走，闭源各自维护 head，升级用 `heads`（复数）。

### 3.2 公开迁移（顶层 `versions/*.py`）

沿用旧「重挂」逻辑：App 开发期生成的 `down_revision` 指向「当时的平台 head」，
安装时重定向到**安装时刻的平台当前 head**，避免多个 App 各自挂旧 head 分叉；App 内部链保持不变。

落盘前后都会校对 revision 是否已存在，装完立即执行迁移建表，**无需重启**。

## 四、公开路由自动挂载

应用自带的 `public_router.py` 在安装后自动挂到 `/api/v1/public/<app_key>`：

- `register_app_public_router(app_key)` 在应用路由动态注册成功后调用；
- 幂等：路径已存在直接返回 True；
- 动态 include 的路由默认追加到末尾，会排在 CMS 兜底通配路由 `/{full_path:path}` 之后而永远匹配不到——
  实现里把新增路由整体移到兜底路由之前，装完即生效；
- 完全无需改底座 `api/v1/__init__.py`。

权限守卫按惯例挂：登录 + 应用启用 + 授权校验；`cms` 额外保留 cms_permission_guard_（避免同路径两份路由的隐式安全边界）。

## 五、升级与回滚

- 更新应用包走商店新版本链路，revision 已存在自动跳过，不会重复建表；
- 回滚时注意闭源迁移目录不在 git 内，需按包的版本说明逐条 downgrade；
- 公开 / 闭源 head 数量不要用「单 head」去判断正常与否——
  **公开视图 1 个 head，全量视图多个 head 是设计使然**。
