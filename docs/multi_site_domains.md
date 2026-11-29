# Cenkor Admin · 多站点域名与 Nginx 配置教程

> 面向：要给第二个、第三个站点绑定域名的人。
> 目标：看完能自己把「新域名 → 独立站点」这条链路跑通，并且知道出问题该看哪里。
>
> 相关文档：[`domain_setup.md`](domain_setup.md)（域名绑定 + SSL 速查）、
> [`nginx_proxy_rewrite.md`](nginx_proxy_rewrite.md)（宝塔 Nginx 反代与伪静态）、
> [`deploy.md`](deploy.md)（端口、路径、排障总手册）。

---

## 0. 先记住一句话

> **Nginx 只按 `server_name` 选 `server {}` 块；到底显示哪个站，是 cenkor-admin 后端按 `Host` 查 `cms_sites.domain` 决定的。**

所以「多站点」不是给每个站复制一套程序，而是：

```
一个后端（8002） + 一个数据库
        │
        ├── a.example.com  ──┐
        ├── b.example.com  ──┼─→ 后端按 Host 查 cms_sites.domain → 取对应站点的内容/主题/配置
        └── c.example.com  ──┘
```

站点之间内容、配置、主题、自动化开关全部隔离，靠的是 `site_scope`（ORM 层自动加 `site_id`）。

---

## 1. 先分清两个域名

这是最容易搞混的地方：

| | 后台域名 | 前台域名（站点管理里绑的） |
|---|---|---|
| 例子 | `admin.cenkor.cn` | `www.cenkor.cn`、`blog.example.com` |
| nginx 指向 | `frontend/admin-web/dist` + `/api/` 转 8002 | 页面回源到 `8002/api/v1/page` |
| 是否写进 `cms_sites.domain` | **不写** | **写** |
| 站点识别方式 | 前端选站点 → 请求头 `X-Site-Id` | 请求的 `Host` 头 |

**站点管理里的「绑定域名」填的是前台域名**，也就是访客打开网站用的那个域名，不是后台域名。

---

## 2. 完整流程（5 步）

```
① 后台建站并保存域名
② 域名商加 DNS A 记录
③ 服务器写 nginx server 块
④ 签 SSL 证书（要 HTTPS 才需要）
⑤ 验证
```

只做 ② 是不行的：DNS 指过来只会落到宝塔默认站点，到不了站点内容。

### ① 后台：站点管理保存域名

进入 **站点管理**，编辑目标站点，把「绑定域名」填成要用的前台域名并保存。

- 保存后写入 `cms_sites.domain`；
- 后端就是靠这个字段按 `Host` 认站；
- 域名重复会被拒绝（409），一个域名只能属于一个站点；
- 保存后打开该站点的「域名状态」面板，它会告诉你下一步还差什么。

### ② 域名商：加 A 记录

| 主机记录 | 类型 | 值 |
|---|---|---|
| `blog`（或 `@`、`www`） | A | 本机公网 IP |

验证：

```bash
dig +short blog.example.com
```

返回本机公网 IP 即生效（通常 1~10 分钟）。

### ③ 服务器：写 nginx 配置并 reload

后台「域名状态」面板在 `dns_ok` 状态会生成可直接粘贴的命令，核心就是写一个 conf 再 reload：

```bash
nginx -t && nginx -s reload
```

具体 conf 长什么样，见下一节。

### ④ SSL 证书

要 `https://` 才需要。用 acme.sh（本机没有 certbot）：

```bash
~/.acme.sh/acme.sh --issue -d blog.example.com -w /www/wwwroot/cenkor-site-v2 --keylength ec-256

~/.acme.sh/acme.sh --install-cert -d blog.example.com --ecc \
  --key-file       /www/server/panel/vhost/cert/blog.example.com/privkey.pem \
  --fullchain-file /www/server/panel/vhost/cert/blog.example.com/fullchain.pem \
  --reloadcmd      "nginx -s reload"
```

签完把 443 的 `listen` 和证书路径补进同一个 conf，再 reload。

### ⑤ 验证

```bash
# 1) HTTP 是否通
curl -I http://blog.example.com/

# 2) HTTPS 是否通
curl -I https://blog.example.com/

# 3) 首页是否是该站的内容（不是主站）
curl -s https://blog.example.com/ | grep -o '<title>[^<]*</title>'
```

---

## 3. Nginx 配置怎么写：三种组织方式

nginx **不关心文件怎么分**，它把 `include` 进来的所有 `server {}` 放在一张表里，按 `server_name` 匹配。以下三种都行，按需要选。

### 方式 A：一个域名一个 conf（推荐）

后台生成的就是这种，落到 `/www/server/panel/vhost/nginx/<域名>.conf`。

优点：宝塔面板能识别、能单独配 SSL、续期互不影响、出问题好定位。

```nginx
# /www/server/panel/vhost/nginx/blog.example.com.conf
server {
    listen 80;
    server_name blog.example.com;

    charset utf-8;
    client_max_body_size 50m;

    # 接口 / 主题静态资源 / 表单 / 评论：原样转后端，不能加页面前缀
    location /api/ {
        proxy_pass http://127.0.0.1:8002;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }

    # 后端挂载的应用静态资源
    location ^~ /.app-assets/ {
        proxy_pass http://127.0.0.1:8002;
        proxy_set_header Host $host;
    }

    # robots.txt 由后端按站点生成
    location = /robots.txt {
        proxy_pass http://127.0.0.1:8002/api/v1/public/robots.txt;
        proxy_set_header Host $host;
    }

    # 页面：拼到 /api/v1/page 后交给后端按站点渲染（首页 / 也走这里）
    location / {
        proxy_pass http://127.0.0.1:8002/api/v1/page$uri$is_args$args;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }

    # acme.sh 用 webroot 签证书需要
    location ^~ /.well-known/acme-challenge/ {
        root /www/wwwroot/cenkor-site-v2;
        default_type text/plain;
    }
}
```

证书签好后，把同一个文件改成：

```nginx
server {
    listen 80;
    server_name blog.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    http2 on;
    server_name blog.example.com;

    ssl_certificate     /www/server/panel/vhost/cert/blog.example.com/fullchain.pem;
    ssl_certificate_key /www/server/panel/vhost/cert/blog.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    charset utf-8;
    client_max_body_size 50m;

    location /api/ {
        proxy_pass http://127.0.0.1:8002;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location ^~ /.app-assets/ {
        proxy_pass http://127.0.0.1:8002;
        proxy_set_header Host $host;
    }

    location = /robots.txt {
        proxy_pass http://127.0.0.1:8002/api/v1/public/robots.txt;
        proxy_set_header Host $host;
    }

    location / {
        proxy_pass http://127.0.0.1:8002/api/v1/page$uri$is_args$args;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

### 方式 B：多个站点合并到一个 conf

适合不想在 vhost 目录里堆一堆文件的人。每个站一个 `server {}` 块，`server_name` 各写各的：

```nginx
# /www/server/panel/vhost/nginx/cenkor-sites.conf
server {
    listen 80;
    server_name a.example.com;
    # ...（内容同方式 A）
}

server {
    listen 80;
    server_name b.example.com;
    # ...（内容同方式 A）
}
```

注意：

- `server_name` 是**全局唯一**的，两个文件写同一个域名会报 `conflicting server name`，且只有第一个生效；
- 宝塔面板的「网站」列表只认「一域名一 conf」，合并文件在面板里看不到；
- 面板某些操作（如一键续期）可能覆盖或遗漏这类文件，改动后自己记得 `nginx -t`。

### 方式 C：一个 server 块写多个域名

因为后端按 `Host` 分发，这个也能跑：

```nginx
server {
    listen 80;
    server_name a.example.com b.example.com c.example.com;

    location / {
        proxy_pass http://127.0.0.1:8002/api/v1/page$uri$is_args$args;
        proxy_set_header Host $host;
        # ...
    }
}
```

三个域名都进同一个块，后端按 `Host` 分别识别成不同站点，**内容/主题/配置自动隔离**。

但 HTTPS 要注意：

- 一个 `listen 443 ssl` 只能挂一张证书；
- 这张证书必须**同时覆盖**这三个域名（多 SAN，或泛域名证书），否则浏览器报证书不匹配；
- 如果每个域名是各自的单域名证书，就必须拆成多个 `server {}` 块。

**结论**：能用，但只在「同一张多域名证书 + 同一后端」时合适。否则用方式 A。

---

## 4. 后台「域名状态」七态

站点管理 → 域名状态，会显示当前卡在哪一步，并生成下一步命令。

| 状态 | 含义 | 你要做什么 |
|---|---|---|
| `unset` | 没绑域名 | 填域名并保存 |
| `dns_missing` | DNS 没解析到本机 | 去域名商加 A 记录 |
| `dns_www_only` | 裸域没解析、www 有 | 改填带 www 的，或给裸域补 A 记录 |
| `ip_mismatch` | 填的是 IP 但不是本机 | 改成域名，或改成本机 IP |
| `dns_ok` | DNS 好了，nginx 还没配 | 复制命令：写 conf + reload + 签证书 |
| `nginx_ok` | nginx 配好了，证书还没好 | 复制命令签证书，然后补 443 配置 |
| `live` | 全部就绪 | 无需操作 |

面板的探测方式是从本机访问该域名（80 通 = nginx 已配；443 握手成功 = 证书已装），不读宝塔那几个 root-only 的证书目录，所以不会因为权限报 500。

---

## 5. 常见问题

### Q1：域名解析了，打开却是主站内容

原因：后台没保存域名，或保存的域名和访问的 Host 不一致。后端按 Host 查不到，就回退到默认站点（id 最小的站点）。

检查：

```bash
# 后台确认 cms_sites.domain 已保存且与访问域名完全一致
curl -s -H "Host: blog.example.com" http://127.0.0.1:8002/api/v1/page/ | grep -o '<title>[^<]*</title>'
```

### Q2：打开是 404

- nginx 没配这个域名 → 请求落到默认站点；
- 或者配了，但 `location /` 的 `proxy_pass` 写成了 `http://127.0.0.1:8002`（少了 `/api/v1/page`），后端根路径没有页面路由。

### Q3：打开是宝塔默认页

DNS 已到本机，但 nginx 里没有这个域名的 `server` 块，命中了 `0.default.conf`。按第 3 节补配置。

### Q4：HTTPS 报证书不匹配

方式 C 的典型问题：一个 `server` 块里放了多个域名，但证书只覆盖其中一个。拆成多个 `server {}`，或换多 SAN / 泛域名证书。

### Q5：nginx 报 `conflicting server name`

同一个域名在两个 `server` 块里都写了。`grep -r "server_name" /www/server/panel/vhost/nginx/` 找出来，只保留一个。

### Q6：页面样式丢失 / 接口 404

- 检查 `location /api/` 是否存在且**没有**拼 `/api/v1/page` 前缀；
- 应用静态资源 `/.app-assets/` 是否也转给了后端。

### Q7：两个站内容串了

- 检查 `cms_sites.domain` 是否重复；
- 后台切换站点靠 `X-Site-Id`，前台靠 `Host`，两者别混用；
- 脚本/定时任务需要显式 `site_scope_for(site_id)`，否则可能走默认行为。

---

## 6. 上线检查清单

- [ ] 后台站点已保存域名，且与访问域名完全一致（小写、不带协议和路径）
- [ ] DNS A 记录指向本机公网 IP，`dig +short` 已验证
- [ ] nginx `server_name` 与域名一致，`nginx -t` 通过
- [ ] `location /` 回源到 `8002/api/v1/page$uri$is_args$args`
- [ ] `location /api/` 原样转 `8002`，没有页面前缀
- [ ] `location ^~ /.app-assets/` 已转后端
- [ ] `Host` 头在反代时保留（`proxy_set_header Host $host;`）
- [ ] HTTPS 证书覆盖该域名，443 配置已补
- [ ] 首页、列表页、详情页、`/sitemap.xml`、`/robots.txt` 各访问一次
- [ ] 后台「域名状态」显示 `live`

---

## 7. 命令速查

```bash
# 看当前所有站点
su - postgres -c "psql -p 5432 -d cenkor -c 'select id,key,name,domain,status from cms_sites order by id;'"

# 查某个 Host 是否被正确认站（看 title）
curl -s -H "Host: blog.example.com" http://127.0.0.1:8002/api/v1/page/ | grep -o '<title>[^<]*</title>'

# 校验并重载 nginx
nginx -t && nginx -s reload

# 看 nginx 日志
tail -f /www/wwwlogs/blog.example.com.log /www/wwwlogs/blog.example.com.error.log
```

---

## 附：关于首页

- 官网 `www.cenkor.cn` 的 `/` 是 **nginx 静态 `index.html`**，不归主题管；
- 用本教程配置的新站点，`/` 会由后端按主题渲染（`is_home` 为真），也就是**每个主题、每个站点都有自己的首页**；
- 想换某站首页风格：站点设置里改 `cms.theme`（`default` / `blog` / `corporate` / `landing`）。
