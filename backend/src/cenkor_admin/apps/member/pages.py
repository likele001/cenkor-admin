"""会员中心 HTML 页面（登录 / 注册 / 个人中心）。

页面不依赖主题：自带一份轻量样式，任何站点、任何主题都能直接使用。
所有写操作走 ``/api/v1/member/page/*``（POST + 303 重定向），
不依赖内联脚本，兼容 nginx 的严格 CSP。
"""

from __future__ import annotations

from datetime import datetime
from html import escape
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cenkor_admin.apps.cms.models import Entry, Site
from cenkor_admin.apps.member import models, services
from cenkor_admin.core.db import get_db
from cenkor_admin.core.site_scope import current_site_id

router = APIRouter()

CSS = """
:root{--pri:#2563eb;--pri-d:#1d4ed8;--bg:#f5f7fb;--card:#fff;--txt:#1f2937;--sub:#6b7280;
--line:#e5e7eb;--ok:#059669;--warn:#d97706;--danger:#dc2626;--radius:12px}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);
font:14px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
a{color:var(--pri);text-decoration:none}
a:hover{text-decoration:underline}
.site-header{background:#fff;border-bottom:1px solid var(--line)}
.site-header .inner{max-width:1080px;margin:0 auto;padding:14px 20px;display:flex;align-items:center;gap:20px}
.brand{font-size:17px;font-weight:700;color:var(--txt)}
.site-nav{margin-left:auto;display:flex;gap:16px;font-size:14px}
.wrap{max-width:1080px;margin:28px auto 48px;padding:0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--radius);padding:22px}
.auth{max-width:420px;margin:56px auto;padding:0 20px}
.auth h1{margin:0 0 6px;font-size:22px}
.auth .sub{color:var(--sub);margin:0 0 20px}
label{display:block;font-weight:600;margin:14px 0 6px;font-size:13px}
input,select,textarea{width:100%;padding:10px 12px;border:1px solid var(--line);
border-radius:8px;font:inherit;background:#fff;color:var(--txt)}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--pri);box-shadow:0 0 0 3px #2563eb1a}
textarea{min-height:88px;resize:vertical}
.btn{display:inline-block;padding:9px 16px;border-radius:8px;border:1px solid transparent;
background:var(--pri);color:#fff;font:inherit;font-weight:600;cursor:pointer;line-height:1.4}
.btn:hover{background:var(--pri-d);text-decoration:none}
.btn.block{width:100%;margin-top:20px;padding:11px}
.btn.ghost{background:#fff;color:var(--txt);border-color:var(--line)}
.btn.ghost:hover{background:#f9fafb}
.btn.small{padding:5px 10px;font-size:12px;font-weight:500}
.btn.danger{background:#fff;color:var(--danger);border-color:#fecaca}
.flash{padding:10px 14px;border-radius:8px;margin-bottom:16px;font-size:13px}
.flash.ok{background:#ecfdf5;color:#047857;border:1px solid #a7f3d0}
.flash.err{background:#fef2f2;color:#b91c1c;border:1px solid #fecaca}
.muted{color:var(--sub)}
.small{font-size:12px}
.grid{display:grid;gap:18px}
.account{display:grid;grid-template-columns:220px 1fr;gap:22px;align-items:start}
@media(max-width:820px){.account{grid-template-columns:1fr}}
.side{background:#fff;border:1px solid var(--line);border-radius:var(--radius);padding:14px 10px}
.me{display:flex;align-items:center;gap:10px;padding:8px 10px 14px;border-bottom:1px solid var(--line);margin-bottom:10px}
.avatar{width:42px;height:42px;border-radius:50%;background:#dbeafe;color:var(--pri);
display:flex;align-items:center;justify-content:center;font-weight:700;overflow:hidden;flex:0 0 auto}
.avatar img{width:100%;height:100%;object-fit:cover}
.tabs a{display:block;padding:9px 12px;border-radius:8px;color:var(--txt);font-size:13px}
.tabs a:hover{background:#f3f4f6;text-decoration:none}
.tabs a.on{background:#eff6ff;color:var(--pri);font-weight:600}
.panel{display:none}
.panel.on{display:block}
h2{font-size:18px;margin:0 0 4px}
h3{font-size:15px;margin:24px 0 10px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
@media(max-width:720px){.stats{grid-template-columns:repeat(2,1fr)}}
.stat{background:#fff;border:1px solid var(--line);border-radius:var(--radius);padding:16px}
.stat .n{font-size:22px;font-weight:700}
.stat .l{color:var(--sub);font-size:12px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{text-align:left;padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:middle}
th{color:var(--sub);font-weight:600;background:#fafafa}
tr:last-child td{border-bottom:none}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;background:#eff6ff;color:var(--pri);font-size:12px}
.tag.gray{background:#f3f4f6;color:var(--sub)}
.tag.green{background:#ecfdf5;color:var(--ok)}
.row{display:flex;gap:10px;flex-wrap:wrap}
.row>*{flex:1;min-width:140px}
.actions{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.inline{display:inline}
.list-item{display:flex;gap:12px;align-items:flex-start;padding:14px 0;border-bottom:1px solid var(--line)}
.list-item:last-child{border-bottom:none}
.list-item .t{font-weight:600}
.spread{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}
"""


def _h(value: Any) -> str:
    return escape("" if value is None else str(value))


def _fmt(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%d %H:%M") if value else "—"


def _site_id() -> int:
    return current_site_id() or 1


async def _site_name(db: AsyncSession) -> str:
    site = await db.get(Site, _site_id())
    name = getattr(site, "name", None) if site else None
    return (name or "会员中心").strip() or "会员中心"


def _layout(
    *,
    title: str,
    site_name: str,
    body: str,
    member: models.Member | None = None,
    flash_ok: str | None = None,
    flash_err: str | None = None,
) -> str:
    if member:
        # 退出用表单，避免 GET 产生副作用
        nav_right = (
            '<a href="/">首页</a><a href="/search/">搜索</a>'
            '<a href="/account">会员中心</a>'
            '<form method="post" action="/api/v1/member/page/logout" class="inline">'
            '<button class="btn small ghost" type="submit">退出登录</button></form>'
        )
    else:
        nav_right = (
            '<a href="/">首页</a><a href="/search/">搜索</a>'
            '<a href="/login">登录</a><a href="/register">注册</a>'
        )
    flash = ""
    if flash_ok:
        flash = f'<div class="flash ok">{_h(flash_ok)}</div>'
    if flash_err:
        flash = f'<div class="flash err">{_h(flash_err)}</div>'
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<title>{_h(title)} · {_h(site_name)}</title>
<style>{CSS}</style>
</head>
<body>
<header class="site-header"><div class="inner">
<a class="brand" href="/">{_h(site_name)}</a>
<nav class="site-nav">{nav_right}</nav>
</div></header>
<main class="wrap">{flash}{body}</main>
</body>
</html>"""


def _redirect_login(request: Request) -> RedirectResponse:
    # nginx 把站点路径改写成 /api/v1/page/... 后转给后端，这里要还原成用户看到的地址，
    # 否则登录后的 next 会带上内部前缀，跳转回来地址栏很难看。
    path = str(request.url.path) or "/account"
    prefix = "/api/v1/page"
    if path.startswith(prefix):
        path = path[len(prefix):] or "/account"
    nxt = quote(path, safe="/")
    return RedirectResponse(f"/login?next={nxt}", status_code=303)


def _login_page(site_name: str, *, next_url: str, error: str | None = None) -> str:
    body = f"""
<div class="auth card">
  <h1>登录会员</h1>
  <p class="sub">登录后可收藏内容、查看积分与消息。</p>
  <form method="post" action="/api/v1/member/page/login">
    <input type="hidden" name="next" value="{_h(next_url)}">
    <label for="identifier">手机号 / 用户名 / 邮箱</label>
    <input id="identifier" name="identifier" autocomplete="username" required>
    <label for="password">密码</label>
    <input id="password" name="password" type="password" autocomplete="current-password" required>
    <button class="btn block" type="submit">登录</button>
  </form>
  <p class="small muted" style="margin-top:16px">还没有账号？<a href="/register">立即注册</a></p>
</div>"""
    return _layout(title="登录", site_name=site_name, body=body, flash_err=error)


def _register_page(site_name: str, *, next_url: str, error: str | None = None) -> str:
    body = f"""
<div class="auth card">
  <h1>注册会员</h1>
  <p class="sub">注册即表示同意本站用户协议与隐私政策。</p>
  <form method="post" action="/api/v1/member/page/register">
    <input type="hidden" name="next" value="{_h(next_url)}">
    <label for="username">用户名</label>
    <input id="username" name="username" required minlength="3" maxlength="40" autocomplete="username">
    <label for="nickname">昵称（选填）</label>
    <input id="nickname" name="nickname" maxlength="80">
    <label for="phone">手机号（选填）</label>
    <input id="phone" name="phone" maxlength="30" autocomplete="tel">
    <label for="email">邮箱（选填）</label>
    <input id="email" name="email" type="email" maxlength="160" autocomplete="email">
    <label for="password">密码</label>
    <input id="password" name="password" type="password" minlength="6" required autocomplete="new-password">
    <label for="password2">确认密码</label>
    <input id="password2" name="password2" type="password" minlength="6" required autocomplete="new-password">
    <button class="btn block" type="submit">注册并登录</button>
  </form>
  <p class="small muted" style="margin-top:16px">已有账号？<a href="/login">直接登录</a></p>
</div>"""
    return _layout(title="注册", site_name=site_name, body=body, flash_err=error)


TABS = (
    ("overview", "概览"),
    ("posts", "我的投稿"),
    ("profile", "个人资料"),
    ("security", "账号安全"),
    ("address", "收货地址"),
    ("points", "积分 / 签到"),
    ("favorite", "我的收藏"),
    ("message", "消息通知"),
    ("level", "等级 / 权益"),
)


async def _account_data(db: AsyncSession, member: models.Member) -> dict[str, Any]:
    level = await services.level_of(db, member)
    point_logs = (
        await db.execute(
            select(models.MemberPointLog)
            .where(models.MemberPointLog.member_id == member.id)
            .order_by(models.MemberPointLog.id.desc())
            .limit(15)
        )
    ).scalars().all()
    addresses = (
        await db.execute(
            select(models.MemberAddress)
            .where(models.MemberAddress.member_id == member.id)
            .order_by(models.MemberAddress.is_default.desc(), models.MemberAddress.id.desc())
        )
    ).scalars().all()
    favorites = (
        await db.execute(
            select(models.MemberFavorite)
            .where(models.MemberFavorite.member_id == member.id)
            .order_by(models.MemberFavorite.id.desc())
            .limit(30)
        )
    ).scalars().all()
    messages = (
        await db.execute(
            select(models.MemberMessage)
            .where(
                or_(
                    models.MemberMessage.member_id == member.id,
                    models.MemberMessage.member_id.is_(None),
                )
            )
            .order_by(models.MemberMessage.id.desc())
            .limit(30)
        )
    ).scalars().all()
    login_logs = (
        await db.execute(
            select(models.MemberLoginLog)
            .where(models.MemberLoginLog.member_id == member.id)
            .order_by(models.MemberLoginLog.id.desc())
            .limit(10)
        )
    ).scalars().all()
    levels = (
        await db.execute(
            select(models.MemberLevel)
            .where(models.MemberLevel.status == "active")
            .order_by(models.MemberLevel.sort, models.MemberLevel.min_points)
        )
    ).scalars().all()
    unread = (
        await db.execute(
            select(func.count())
            .select_from(models.MemberMessage)
            .where(
                or_(
                    models.MemberMessage.member_id == member.id,
                    models.MemberMessage.member_id.is_(None),
                ),
                models.MemberMessage.is_read.is_(False),
            )
        )
    ).scalar_one()
    from cenkor_admin.apps.cms.feature_flags import get_features

    try:
        can_post = bool((await get_features(db, member.site_id or 1)).get("member_post"))
    except ValueError:
        can_post = False
    posts = []
    if can_post:
        posts = (
            await db.execute(
                select(Entry)
                .where(
                    Entry.member_id == member.id,
                    Entry.origin == "member",
                    Entry.deleted_at.is_(None),
                )
                .order_by(Entry.id.desc())
                .limit(50)
            )
        ).scalars().all()
    return {
        "level": level,
        "point_logs": point_logs,
        "addresses": addresses,
        "favorites": favorites,
        "messages": messages,
        "login_logs": login_logs,
        "levels": levels,
        "unread": int(unread or 0),
        "checked_in": await services.has_checked_in_today(db, member.id),
        "can_post": can_post,
        "posts": posts,
    }


def _avatar(member: models.Member) -> str:
    if member.avatar:
        return f'<span class="avatar"><img src="{_h(member.avatar)}" alt=""></span>'
    ch = (member.nickname or member.username or "M")[0]
    return f'<span class="avatar">{_h(ch.upper())}</span>'


def _overview(member: models.Member, data: dict[str, Any]) -> str:
    level = data["level"]
    next_level = None
    for row in data["levels"]:
        if int(row.min_points or 0) > int(member.points or 0):
            next_level = row
            break
    progress = ""
    if level is not None and next_level is not None:
        prev_points = int(level.min_points or 0)
        target = max(int(next_level.min_points or 0), prev_points + 1)
        pct = min(100, max(0, round((int(member.points or 0) - prev_points) * 100 / (target - prev_points))))
        progress = f"""
        <div style="margin-top:12px">
          <div class="spread small muted"><span>距离「{_h(next_level.name)}」还差
          {max(0, target - int(member.points or 0))} 积分</span><span>{pct}%</span></div>
          <div style="height:8px;background:#eef2f7;border-radius:999px;margin-top:6px;overflow:hidden">
            <div style="width:{pct}%;height:100%;background:var(--pri)"></div>
          </div>
        </div>"""
    return f"""
<div class="stats">
  <div class="stat"><div class="n">{member.points}</div><div class="l">我的积分</div></div>
  <div class="stat"><div class="n">{data['unread']}</div><div class="l">未读消息</div></div>
  <div class="stat"><div class="n">{len(data['favorites'])}</div><div class="l">收藏内容</div></div>
  <div class="stat"><div class="n">{len(data['addresses'])}</div><div class="l">收货地址</div></div>
</div>
<div class="card" style="margin-top:18px">
  <div class="spread">
    <div>
      <h2>{_h(member.nickname or member.username)}</h2>
      <p class="muted small" style="margin:4px 0 0">账号：{_h(member.username)} ·
      等级：<span class="tag">{_h(level.name if level else '普通会员')}</span></p>
    </div>
    <div class="actions">
      <a class="btn small ghost" href="?tab=profile">完善资料</a>
      <a class="btn small ghost" href="?tab=points">积分签到</a>
    </div>
  </div>
  {progress}
</div>
<div class="card" style="margin-top:18px">
  <h3 style="margin-top:0">最近登录</h3>
  <table><thead><tr><th>时间</th><th>IP</th><th>动作</th></tr></thead><tbody>
  {''.join(
      f'<tr><td>{_fmt(row.created_at)}</td><td>{_h(row.ip or "-")}</td>'
      f'<td>{_h(_action_label(row.action))}</td></tr>'
      for row in data['login_logs'][:5]
  ) or '<tr><td colspan="3" class="muted">暂无记录</td></tr>'}
  </tbody></table>
</div>"""


def _action_label(action: str) -> str:
    return {
        "login": "登录",
        "register": "注册",
        "password": "修改密码",
        "profile": "修改资料",
        "logout": "退出",
    }.get(action or "", action or "-")


def _profile_panel(member: models.Member) -> str:
    gender = member.gender or "unknown"
    options = "".join(
        f'<option value="{key}"{" selected" if gender == key else ""}>{label}</option>'
        for key, label in (("unknown", "保密"), ("male", "男"), ("female", "女"))
    )
    return f"""
<div class="card">
  <h2>个人资料</h2>
  <p class="muted small">手机号与邮箱可用于登录和找回账号，请谨慎修改。</p>
  <form method="post" action="/api/v1/member/page/profile">
    <div class="row">
      <div><label for="nickname">昵称</label>
        <input id="nickname" name="nickname" maxlength="80" value="{_h(member.nickname or '')}"></div>
      <div><label for="gender">性别</label>
        <select id="gender" name="gender">{options}</select></div>
    </div>
    <div class="row">
      <div><label for="phone">手机号</label>
        <input id="phone" name="phone" maxlength="30" value="{_h(member.phone or '')}"></div>
      <div><label for="email">邮箱</label>
        <input id="email" name="email" type="email" maxlength="160" value="{_h(member.email or '')}"></div>
    </div>
    <div class="row">
      <div><label for="birthday">生日</label>
        <input id="birthday" name="birthday" type="date"
          value="{member.birthday.isoformat() if member.birthday else ''}"></div>
      <div><label for="avatar">头像地址</label>
        <input id="avatar" name="avatar" maxlength="500" placeholder="https://..."
          value="{_h(member.avatar or '')}"></div>
    </div>
    <label for="bio">个人简介</label>
    <textarea id="bio" name="bio" maxlength="500">{_h(member.bio or '')}</textarea>
    <button class="btn" type="submit" style="margin-top:16px">保存资料</button>
  </form>
</div>"""


def _security_panel(member: models.Member, data: dict[str, Any]) -> str:
    logs = "".join(
        f"<tr><td>{_fmt(row.created_at)}</td><td>{_h(row.ip or '-')}</td>"
        f"<td>{_h(_action_label(row.action))}</td>"
        f"<td>{_h((row.user_agent or '-')[:60])}</td></tr>"
        for row in data["login_logs"]
    ) or '<tr><td colspan="4" class="muted">暂无记录</td></tr>'
    return f"""
<div class="card">
  <h2>账号安全</h2>
  <h3>修改密码</h3>
  <form method="post" action="/api/v1/member/page/password">
    <div class="row">
      <div><label for="old_password">原密码</label>
        <input id="old_password" name="old_password" type="password" required autocomplete="current-password"></div>
      <div><label for="new_password">新密码</label>
        <input id="new_password" name="new_password" type="password" minlength="6" required autocomplete="new-password"></div>
      <div><label for="new_password2">确认新密码</label>
        <input id="new_password2" name="new_password2" type="password" minlength="6" required autocomplete="new-password"></div>
    </div>
    <button class="btn" type="submit" style="margin-top:16px">更新密码</button>
    <p class="small muted">修改密码后其他设备的登录状态会失效。</p>
  </form>
</div>
<div class="card" style="margin-top:18px">
  <h3 style="margin-top:0">登录与操作记录</h3>
  <table><thead><tr><th>时间</th><th>IP</th><th>动作</th><th>设备</th></tr></thead>
  <tbody>{logs}</tbody></table>
</div>"""


def _address_panel(data: dict[str, Any]) -> str:
    items = []
    for row in data["addresses"]:
        region = " ".join(filter(None, [row.province, row.city, row.district]))
        badge = '<span class="tag green">默认</span>' if row.is_default else ""
        default_btn = (
            ""
            if row.is_default
            else f"""<form method="post" class="inline"
              action="/api/v1/member/page/address/{row.id}/default">
              <button class="btn small ghost" type="submit">设为默认</button></form>"""
        )
        items.append(
            f"""<div class="list-item">
              <div style="flex:1">
                <div class="t">{_h(row.receiver)} {badge}</div>
                <div class="small muted">{_h(row.phone)} · {_h(region)} {_h(row.detail)}</div>
              </div>
              <div class="actions">{default_btn}
                <form method="post" class="inline"
                  action="/api/v1/member/page/address/{row.id}/delete">
                  <button class="btn small danger" type="submit">删除</button></form>
              </div>
            </div>"""
        )
    return f"""
<div class="card">
  <h2>收货地址</h2>
  <p class="muted small">内容站点可不填；有实物商品时用于发货。</p>
  <div style="margin-top:8px">{''.join(items) or '<p class="muted small">还没有地址</p>'}</div>
</div>
<div class="card" style="margin-top:18px">
  <h3 style="margin-top:0">新增地址</h3>
  <form method="post" action="/api/v1/member/page/address/add">
    <div class="row">
      <div><label for="receiver">收货人</label><input id="receiver" name="receiver" required maxlength="60"></div>
      <div><label for="aphone">手机号</label><input id="aphone" name="phone" required maxlength="30"></div>
    </div>
    <div class="row">
      <div><label for="province">省</label><input id="province" name="province" maxlength="60"></div>
      <div><label for="city">市</label><input id="city" name="city" maxlength="60"></div>
      <div><label for="district">区/县</label><input id="district" name="district" maxlength="60"></div>
    </div>
    <label for="detail">详细地址</label>
    <input id="detail" name="detail" required maxlength="300">
    <label style="display:flex;align-items:center;gap:8px;margin-top:14px">
      <input type="checkbox" name="is_default" value="1" style="width:auto"> 设为默认地址
    </label>
    <button class="btn" type="submit" style="margin-top:16px">保存地址</button>
  </form>
</div>"""


def _points_panel(member: models.Member, data: dict[str, Any]) -> str:
    rows = "".join(
        f"<tr><td>{_fmt(row.created_at)}</td><td>{_h(row.reason or row.kind)}</td>"
        f"<td style=\"color:{'var(--ok)' if row.change > 0 else 'var(--danger)'}\">"
        f"{'+' if row.change > 0 else ''}{row.change}</td><td>{row.balance}</td></tr>"
        for row in data["point_logs"]
    ) or '<tr><td colspan="4" class="muted">暂无积分记录</td></tr>'
    checkin = (
        '<span class="tag gray">今天已签到</span>'
        if data["checked_in"]
        else f"""<form method="post" class="inline" action="/api/v1/member/page/checkin">
          <button class="btn small" type="submit">立即签到 +{services.CHECKIN_POINTS}</button></form>"""
    )
    return f"""
<div class="card">
  <div class="spread">
    <div><h2>我的积分</h2>
      <p class="muted small" style="margin:4px 0 0">当前积分 <strong style="font-size:20px">{member.points}</strong></p></div>
    <div>{checkin}</div>
  </div>
</div>
<div class="card" style="margin-top:18px">
  <h3 style="margin-top:0">积分明细</h3>
  <table><thead><tr><th>时间</th><th>说明</th><th>变动</th><th>余额</th></tr></thead>
  <tbody>{rows}</tbody></table>
</div>"""


def _favorite_panel(data: dict[str, Any]) -> str:
    items = "".join(
        f"""<div class="list-item">
          <div style="flex:1">
            <div class="t"><a href="{_h(row.url)}" target="_blank" rel="noopener">{_h(row.title)}</a></div>
            <div class="small muted">{_h(row.url)} · {_fmt(row.created_at)}</div>
          </div>
          <form method="post" class="inline" action="/api/v1/member/page/favorite/{row.id}/delete">
            <button class="btn small danger" type="submit">移除</button></form>
        </div>"""
        for row in data["favorites"]
    )
    return f"""
<div class="card">
  <h2>我的收藏</h2>
  <div style="margin-top:8px">{items or '<p class="muted small">还没有收藏内容</p>'}</div>
</div>
<div class="card" style="margin-top:18px">
  <h3 style="margin-top:0">收藏新内容</h3>
  <form method="post" action="/api/v1/member/page/favorite/add">
    <div class="row">
      <div><label for="ftitle">标题</label><input id="ftitle" name="title" required maxlength="200"></div>
      <div><label for="furl">链接</label><input id="furl" name="url" required maxlength="500" placeholder="/article/xxx"></div>
    </div>
    <button class="btn" type="submit" style="margin-top:16px">加入收藏</button>
  </form>
</div>"""


def _message_panel(data: dict[str, Any]) -> str:
    items = "".join(
        f"""<div class="list-item">
          <div style="flex:1">
            <div class="t">{_h(row.title)}
              {'<span class="tag">未读</span>' if not row.is_read else ''}</div>
            <div class="small muted">{_fmt(row.created_at)} · {_h(row.category)}</div>
            {f'<div style="margin-top:6px">{_h(row.body)}</div>' if row.body else ''}
          </div>
        </div>"""
        for row in data["messages"]
    )
    return f"""
<div class="card">
  <div class="spread">
    <div><h2>消息通知</h2><p class="muted small">未读 {data['unread']} 条</p></div>
    <form method="post" action="/api/v1/member/page/messages/read-all">
      <button class="btn small ghost" type="submit">全部标为已读</button></form>
  </div>
  <div style="margin-top:8px">{items or '<p class="muted small">暂无消息</p>'}</div>
</div>"""


def _level_panel(member: models.Member, data: dict[str, Any]) -> str:
    current = data["level"]
    benefits = ""
    if current and current.benefits:
        benefits = "<ul>" + "".join(f"<li>{_h(item)}</li>" for item in current.benefits) + "</ul>"
    rows = "".join(
        f"""<tr><td>{_h(row.name)}{' <span class="tag">当前</span>' if current and row.id == current.id else ''}</td>
        <td>{row.min_points}</td>
        <td>{(f'{row.discount_percent/10:.1f} 折' if row.discount_percent and row.discount_percent < 100 else '无折扣')}</td>
        <td>{'免费' if not row.price_cents else f'¥{row.price_cents/100:.2f}'}</td>
        <td>{_h('、'.join(row.benefits or [])) or '-'}</td></tr>"""
        for row in data["levels"]
    ) or '<tr><td colspan="5" class="muted">管理员还没有配置等级</td></tr>'
    return f"""
<div class="card">
  <h2>等级与权益</h2>
  <p class="muted small">当前等级：<span class="tag">{_h(current.name if current else '普通会员')}</span>
    · 当前积分 {member.points}</p>
  {benefits}
  <p class="small muted">等级由积分自动升级；付费会员可由管理员开通。</p>
</div>
<div class="card" style="margin-top:18px">
  <h3 style="margin-top:0">等级一览</h3>
  <table><thead><tr><th>等级</th><th>所需积分</th><th>折扣</th><th>价格</th><th>权益</th></tr></thead>
  <tbody>{rows}</tbody></table>
</div>"""


_POST_STATUS = {
    "draft": ("草稿", "gray"),
    "pending": ("待审核", ""),
    "scheduled": ("定时发布", ""),
    "published": ("已发布", "green"),
    "rejected": ("未通过", "gray"),
    "offline": ("已下线", "gray"),
}


def _posts_panel(member: models.Member, data: dict[str, Any]) -> str:
    if not data.get("can_post"):
        return """
<div class="card">
  <h2>我的投稿</h2>
  <p class="muted small">本站暂未开启会员投稿，如需发布内容请联系管理员。</p>
</div>"""
    items = []
    for row in data["posts"]:
        label, tone = _POST_STATUS.get(row.status, (row.status or "-", "gray"))
        cls = f"tag {tone}".strip()
        items.append(
            f"""<div class="list-item">
              <div style="flex:1">
                <div class="t">{_h(row.title)}</div>
                <div class="small muted">提交于 {_fmt(row.created_at)}</div>
              </div>
              <div class="actions">
                <span class="{cls}">{_h(label)}</span>
                <form method="post" class="inline"
                  action="/api/v1/member/page/post/{row.id}/delete">
                  <button class="btn small danger" type="submit">删除</button></form>
              </div>
            </div>"""
        )
    return f"""
<div class="card">
  <div class="spread">
    <div>
      <h2>我的投稿</h2>
      <p class="muted small" style="margin:4px 0 0">
        提交后进入待审核队列，管理员通过后才会在站点前台展示。</p>
    </div>
  </div>
  <div style="margin-top:8px">{''.join(items) or '<p class="muted small">还没有投稿</p>'}</div>
</div>
<div class="card" style="margin-top:18px">
  <h3 style="margin-top:0">新建投稿</h3>
  <form method="post" action="/api/v1/member/page/post-create">
    <label for="post_title">标题</label>
    <input id="post_title" name="title" required maxlength="200">
    <label for="post_body">正文</label>
    <textarea id="post_body" name="body" required maxlength="20000"
      style="min-height:220px" placeholder="支持 Markdown 语法"></textarea>
    <button class="btn" type="submit" style="margin-top:16px">提交审核</button>
  </form>
</div>"""


def _account_page(
    member: models.Member,
    data: dict[str, Any],
    *,
    site_name: str,
    tab: str,
    flash_ok: str | None,
    flash_err: str | None,
) -> str:
    panels = {
        "overview": _overview(member, data),
        "posts": _posts_panel(member, data),
        "profile": _profile_panel(member),
        "security": _security_panel(member, data),
        "address": _address_panel(data),
        "points": _points_panel(member, data),
        "favorite": _favorite_panel(data),
        "message": _message_panel(data),
        "level": _level_panel(member, data),
    }
    tabs_html = "".join(
        f'<a class="{"on" if key == tab else ""}" href="?tab={key}#">{label}</a>'
        for key, label in TABS
        if key != "posts" or data.get("can_post")
    )
    body = f"""
<div class="account">
  <aside class="side">
    <div class="me">{_avatar(member)}
      <div><div style="font-weight:700">{_h(member.nickname or member.username)}</div>
        <div class="small muted">{_h(member.username)}</div></div>
    </div>
    <nav class="tabs">{tabs_html}</nav>
  </aside>
  <section>{panels.get(tab, panels['overview'])}</section>
</div>"""
    return _layout(
        title="会员中心",
        site_name=site_name,
        body=body,
        member=member,
        flash_ok=flash_ok,
        flash_err=flash_err,
    )


# ---------------------------------------------------------------- GET 页面


@router.get("/login", include_in_schema=False)
async def login_page(
    request: Request, next: str = "/account", error: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    member = await services.load_member_from_request(request, db)
    if member is not None:
        return RedirectResponse(next or "/account", status_code=303)
    return HTMLResponse(_login_page(await _site_name(db), next_url=next, error=error))


@router.get("/register", include_in_schema=False)
async def register_page(
    request: Request, next: str = "/account", error: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    member = await services.load_member_from_request(request, db)
    if member is not None:
        return RedirectResponse(next or "/account", status_code=303)
    return HTMLResponse(_register_page(await _site_name(db), next_url=next, error=error))


@router.get("/account", include_in_schema=False)
async def account_page(
    request: Request,
    tab: str = "overview",
    msg: str | None = None,
    error: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> Response:
    member = await services.load_member_from_request(request, db)
    if member is None:
        return _redirect_login(request)
    valid_tabs = {key for key, _ in TABS}
    current = tab if tab in valid_tabs else "overview"
    data = await _account_data(db, member)
    return HTMLResponse(
        _account_page(
            member,
            data,
            site_name=await _site_name(db),
            tab=current,
            flash_ok=msg,
            flash_err=error,
        )
    )
