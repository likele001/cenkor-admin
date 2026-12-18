"""Cenkor Admin · 配置层（从 .env 加载，跨 DB 兼容）"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from cenkor_admin import __version__ as _PKG_VERSION


def _find_env_file() -> str | None:
    """按优先级查找 .env 文件（兼容宝塔 / Docker / 手动启动等各种 CWD）"""
    candidates = [
        Path.cwd() / ".env",
        Path.cwd().parent / ".env",
        Path(__file__).resolve().parent.parent.parent.parent / ".env",
        Path(os.environ.get("HOME", "/tmp")) / ".env",
    ]
    for p in candidates:
        if p.exists():
            return str(p.resolve())
    return ".env"


class Settings(BaseSettings):
    """应用配置 - 全部从环境变量读取，缺省值只用于 dev。"""

    model_config = SettingsConfigDict(
        env_file=_find_env_file(),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- 应用 ----
    APP_NAME: str = "Cenkor Admin"
    APP_VERSION: str = _PKG_VERSION
    APP_ENV: Literal["development", "staging", "production"] = "development"
    DEBUG: bool = True

    # ---- 核心版本检查（升级提示）----
    # 是否启用「发现新版本」检查（spoke 向官方云查询核心最新版本）
    RELEASE_CHECK_ENABLED: bool = True
    # 查询地址；留空则回退到 CENKOR_CLOUD_URL。两者都为空 = 本机即中心，不联网检查
    RELEASE_CHECK_URL: str = ""
    # 检查结果缓存时长（小时），避免每次进工作台都打中心
    RELEASE_CHECK_TTL_HOURS: int = 6

    # ---- 核心升级资源库（后台「在线升级 > 资源库」下拉用）----
    # 远程 releases.json 清单（结构 [{version, channel, released_at, pkg_url, size, notes}, ...]）
    CORE_RELEASES_URL: str = "https://cenkor.cn/api/releases.json"
    # 远程清单鉴权 token（走 Authorization: Bearer <token>）；空 = 不带鉴权
    CORE_RELEASES_TOKEN: str = ""
    # 远程清单缓存时长（秒），避免每次进升级页都打远程
    CORE_RELEASES_TTL_SECONDS: int = 300
    # 「下载到本地」的目标目录
    CORE_RELEASES_DOWNLOAD_DIR: str = "/www/wwwroot/cenkor-admin/release"

    # ---- 安全 ----
    SECRET_KEY: str = "dev-secret-change-me-32-bytes-min"
    # 历史 SECRET_KEY 列表（用于轮换：旧 token 仍可解码，但新 token 用新 key）
    SECRET_KEY_OLD: str = ""  # 逗号分隔
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    # Cookie Secure（生产应为 True）
    COOKIE_SECURE: bool = False
    # 限流（API 调用频率）
    RATE_LIMIT_PER_MINUTE: int = 300

    @property
    def secret_keys(self) -> list[str]:
        """所有有效的 SECRET_KEY（包含历史的）"""
        keys = [self.SECRET_KEY]
        if self.SECRET_KEY_OLD:
            for k in self.SECRET_KEY_OLD.split(","):
                k = k.strip()
                if k and k not in keys:
                    keys.append(k)
        return keys

    # ---- 数据库 ----
    DATABASE_URL: str = "postgresql+asyncpg://cenkor:change-me-in-env@localhost:5432/cenkor"
    DATABASE_URL_SYNC: str = "postgresql+psycopg2://cenkor:change-me-in-env@localhost:5432/cenkor"
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_ECHO: bool = False

    # ---- Redis ----
    REDIS_URL: str = "redis://localhost:6379/0"

    # ---- S3 / MinIO ----
    S3_ENDPOINT: str = "http://localhost:9000"
    S3_API_PORT: int = 9000  # 公网访问的端口（Docker 映射后的端口）
    S3_ACCESS_KEY: str = "minio"
    S3_SECRET_KEY: str = "minio12345"
    S3_BUCKET_PUBLIC: str = "cenkor-public"
    S3_BUCKET_PRIVATE: str = "cenkor-private"
    S3_REGION: str = "us-east-1"

    # ---- 飞书 OAuth ----
    FEISHU_APP_ID: str = ""
    FEISHU_APP_SECRET: str = ""
    FEISHU_REDIRECT_URI: str = "http://localhost:5173/auth/feishu/callback"

    # ---- CORS ----
    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:8000"

    # ---- SMTP（忘记密码 / 通知邮件；本期 P1 接入）----
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "noreply@cenkor.cn"
    SMTP_USE_TLS: bool = True

    # ---- 公网 ----
    PUBLIC_BASE_URL: str = "http://localhost:8000"

    # ---- 门户官网（应用市场绑定确认页）----
    # 仅用于生成「去门户确认绑定」的链接；授权中心与客户实例都读它
    PORTAL_PUBLIC_URL: str = "https://portal.cenkor.cn"

    # ---- 应用授权中心（生态收费）----
    # 留空 = 本机即授权中心（自营部署：签发与校验同库）
    # 填 https://portal.cenkor.cn = 客户实例，向该地址激活 / 心跳 / 拉包
    # ---- 官方应用市场（开源层：目录浏览 + 授权码安装）----
    # 留空则回退 PORTAL_PUBLIC_URL（默认 https://portal.cenkor.cn）
    # 与 CENKOR_CLOUD_URL 解耦：后者决定本机是授权中心还是客户实例，
    # 而市场目录是公开数据，两种角色都应能浏览。
    MARKET_HUB_URL: str = ""
    CENKOR_CLOUD_URL: str = ""
    # 授权中心不可达时的离线宽限天数（超期后收费应用停止放行）
    LICENSE_OFFLINE_GRACE_DAYS: int = 15
    # 心跳间隔（小时）
    LICENSE_HEARTBEAT_HOURS: int = 24

    # ---- AI（OpenAI 兼容协议，可指向 DeepSeek / 通义 / Moonshot / vLLM 等）----
    # 总开关：关闭时 AI 相关路由不注册，前端也拿不到入口。
    # 真正的可用条件 = AI_ENABLED 且 AI_API_KEY 非空（见 core.llm.ai_enabled）
    AI_ENABLED: bool = False
    # 仅用于溯源标注，不影响协议（协议永远是 OpenAI 兼容）
    AI_PROVIDER: str = "openai"
    AI_BASE_URL: str = "https://api.openai.com/v1"
    # 密钥一律从 .env 注入，禁止写进代码或默认值
    AI_API_KEY: str = ""
    AI_CHAT_MODEL: str = "gpt-4o-mini"
    AI_EMBED_MODEL: str = "text-embedding-3-small"
    # embedding 单独走另一家服务商（常见：chat 用 DeepSeek 省钱，embedding 用通义）。
    # 两个都留空 = 与 chat 共用同一服务商。
    AI_EMBED_BASE_URL: str = ""
    AI_EMBED_API_KEY: str = ""
    # 期望维度，仅作参考；实际维度以接口返回为准（会写入 cms_embeddings.dim）
    AI_EMBED_DIM: int = 1536
    AI_TIMEOUT_SECONDS: int = 60
    AI_MAX_RETRIES: int = 2
    AI_TEMPERATURE: float = 0.3
    # 单次向量化批大小（embedding 接口通常有批量上限，过大易 400）
    AI_EMBED_BATCH: int = 32
    # 视觉模型：留空 = 该能力未启用。通道与密钥继承上面的 chat 配置
    # （绝大多数 OpenAI 兼容站 chat 与 vision 同 base_url）。
    AI_VISION_MODEL: str = ""
    # 图片生成：同上，留空则不具备出图能力。部分站点图片走独立 base_url。
    AI_IMAGE_BASE_URL: str = ""
    AI_IMAGE_API_KEY: str = ""
    AI_IMAGE_MODEL: str = ""

    # 月度 AI 成本上限（元）。按自然月（北京时间）统计 status=ok 的成本快照。
    # 0 = 不限；达到上限后所有 AI 写操作返回 429，避免脚本跑飞打爆账单。
    AI_MONTHLY_COST_LIMIT_CNY: float = 0.0

    # 后台可视化配置说明：
    # 以上 AI_* 是「环境变量兜底」路径。正式用法是在后台 AI 设置里添加服务商
    # 并按能力绑定模型，配置来源见 apps/cms/ai/registry.py（DB 优先，.env 兜底）。

    # ---- MCP（Agent 接入）----
    # MCP 端点鉴权密钥；留空则拒绝外部调用（后台调试用 /mcp/tools）
    MCP_API_KEY: str = ""
    MCP_ENABLED: bool = True
    # 写权限总闸门：false 时 Agent 只能读，create/update/publish 一律拒绝。
    # 必须在这里定义字段 —— 只在代码里 getattr 默认值的话，.env 怎么设都不生效。
    MCP_ALLOW_WRITE: bool = True
    # 该 MCP 密钥被授予的权限码（逗号分隔，对齐 REST 的 cms:entries:read/write 等）。
    # 留空 = 默认授予读 + 写（与历史行为一致，不收紧）；只填 read 则写类工具被拒绝。
    # 接缝：下一期密钥绑角色时，把授予集合换成角色权限即可，工具侧无需改动。
    MCP_PERMISSIONS: str = ""
    # 内容引擎端点的细分权限校验（apps/cms/rbac_guard.py）。
    # 默认开启；出问题置 false 可退回「登录即可」。
    CMS_RBAC_ENFORCE: bool = True

    # ---- 角色绑站 / 越站拦截（P1-4b）----
    # 开启后：非超管只能访问其角色授权站点；当前站点不在授权集合内 → 403。
    # 默认关闭（fail-open），保持现网「登录即可、按站点上下文过滤」的行为；
    # 等后台把各角色站点配好、确认无误后再置 true 启用硬拦截。
    CMS_SITE_BIND_ENFORCED: bool = False

    # ---- Host 白名单（P0-5）----
    # 开启后：前台站点请求的 Host 必须命中站点 domain/allowed_hosts 或豁免主机，
    # 否则明确拒绝。默认关闭，保持现网「未绑定回落默认站」的行为；
    # 确认域名绑定就绪后再置 true。
    CMS_HOST_CHECK_ENABLED: bool = False
    # 额外放行主机（逗号分隔，小写，不含协议/端口）：后台管理域名、内网等。
    CMS_HOST_ALLOWED_HOSTS: str = ""

    # ---- CMS 公开页静态缓存（模板系统 P2）----
    # 后端渲染详情页后把 HTML 落盘，nginx try_files 命中就不回源。
    # 关掉 = 全部 miss = 自动回落动态渲染，等于没开过，可随时应急。
    # 注意字段必须声明在这里：只在代码里 os.environ 读取的话，.env 怎么配都不生效。
    CMS_STATIC_CACHE: bool = False
    # 落盘根目录，留空用 backend/var/htmlcache
    CMS_STATIC_CACHE_ROOT: str = ""

    # ---- 域名绑定探测（多站点）----
    # 后台「域名状态」会给运营生成可直接粘贴的 nginx / 证书命令，
    # 这几条路径写死在代码里的话，换台机器（非宝塔目录结构）就得改源码。
    # 默认值对齐宝塔；裸机部署时用环境变量覆盖即可。
    CMS_NGINX_VHOST_DIR: str = "/www/server/panel/vhost/nginx"
    CMS_CERT_DIR: str = "/www/server/panel/vhost/cert"
    # 后端自身监听端口：生成的 nginx 反代要指到它
    CMS_DOMAIN_BACKEND_PORT: int = 8002

    # ---- 主题脚本权限（模板市场第四期）----
    # 是否允许主题自带的同源脚本（assets/*.js）执行。**默认关闭**。
    #
    # 同源脚本与站点同权：能读 cookie、能以访客身份调后台接口、能改整个页面。
    # 这不是"主题文件"应该有的能力，而 CSP 的 script-src 'self' 只管脚本从哪来、
    # 不管脚本做什么 —— 所以信任一个模板的 js 等于信任它的作者。
    #
    # 需要交互的模板请用 {{ widget() }}：它跑在 iframe 沙箱里（opaque origin），
    # 不需要这个开关。只有在完全信任来源（比如自己写的、审过的）时才打开。
    CMS_THEME_ALLOW_JS: bool = False

    @property
    def ai_ready(self) -> bool:
        """AI 是否真正可用（开关 + 密钥双检）"""
        return bool(self.AI_ENABLED and self.AI_API_KEY)

    @property
    def ai_embed_ready(self) -> bool:
        """语义检索是否可用（需要 embed 模型名 + 对应密钥）"""
        if not self.ai_ready:
            return False
        if not self.AI_EMBED_MODEL:
            return False
        return bool(self.AI_EMBED_API_KEY or self.AI_API_KEY)

    @property
    def db_dialect(self) -> str:
        """返回当前数据库方言（postgresql | mysql | sqlite | unknown）"""
        url = self.DATABASE_URL.lower()
        if "postgresql" in url or "postgres" in url:
            return "postgresql"
        if "mysql" in url:
            return "mysql"
        if "sqlite" in url:
            return "sqlite"
        return "unknown"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def cms_host_allowed_list(self) -> list[str]:
        return [h.strip().lower() for h in self.CMS_HOST_ALLOWED_HOSTS.split(",") if h.strip()]

    @property
    def is_postgres(self) -> bool:
        return self.db_dialect == "postgresql"

    @property
    def is_mysql(self) -> bool:
        return self.db_dialect == "mysql"

    @property
    def is_sqlite(self) -> bool:
        return self.db_dialect == "sqlite"

    def assert_production_ready(self) -> None:
        """生产环境启动安全断言（main.lifespan 调用）。

        历史上出过「宝塔环境文件只设 APP_ENV=production、其余全默认」的事故：
        默认 SECRET_KEY 意味着任何人能伪造 JWT。与其静默跑在默认密钥上，
        不如启动即炸，把配置错误暴露在部署阶段而不是被入侵之后。
        """
        if self.APP_ENV != "production":
            return
        problems: list[str] = []
        if self.SECRET_KEY == "dev-secret-change-me-32-bytes-min" or len(self.SECRET_KEY) < 32:
            problems.append("SECRET_KEY 仍为默认值或长度不足 32 字节")
        if "*" in self.cors_origins_list:
            problems.append("CORS_ORIGINS 含通配符 *（生产禁止）")
        if problems:
            raise RuntimeError("生产配置安全检查未通过：" + "；".join(problems))


@lru_cache
def get_settings() -> Settings:
    # 强制从 .env 加载，覆盖可能继承的旧环境变量
    env_path = _find_env_file()
    if env_path and os.path.exists(env_path):
        try:
            from dotenv import dotenv_values

            overrides = {k: v for k, v in dotenv_values(env_path).items() if v is not None}
            return Settings(**overrides)
        except ImportError:
            pass
    return Settings()
